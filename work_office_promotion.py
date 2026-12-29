"""work_office_promotion.py: Tahap 4A backend promosi semi-otomatis `/work/office`.

Ruang lingkup:
- Evaluasi kelayakan promosi antar-tier berdasarkan total shift selesai dan
  rata-rata akurasi (tanpa menimpa `status` utama `PERMANENT`).
- 3 mode ujian acak dengan validasi ketat di server & zero secret leakage:
  1. `advanced_quiz`: soal analisis parametrik acak (3 soal Junior / 4 soal Senior),
     timer ketat server (90s / 120s), lulus >= 2/3 (Junior) atau >= 3/4 (Senior).
  2. `vault_defense`: turn-based grid 3 jalur x 4 baris, stage dinamis (default 2 Junior /
     3 Senior, dapat diatur admin 1–6), resolusi gelombang & pertempuran deterministik di server.
  3. `rapid_validation`: pilih acak `moving_target` (4x4 / 5x5 + jebakan "Anomali", 45s)
     atau `number_sequence` (1..12 / 1..16, 45s–55s) dengan validasi nonce, step_index,
     deadline ketat, dan deteksi anti-cheat klik terlalu cepat (< 80 ms).
- Cooldown kegagalan ujian berbasis hari kalender WIB (UTC+7).
- Tier `hrd` tetap khusus pengangkatan manual Admin (tidak pernah melalui ujian ini).
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta
import hmac
import os
import secrets
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
import uuid

from file_lock import get_process_file_lock
import work_office_service as wos


# ═══════════════════════════════════════════════════════════════
# KONSTANTA & RE-EXPORT
# ═══════════════════════════════════════════════════════════════

PROMOTION_STATUS_NONE = wos.PROMOTION_STATUS_NONE
PROMOTION_STATUS_ELIGIBLE = wos.PROMOTION_STATUS_ELIGIBLE
PROMOTION_STATUS_EXAM_IN_PROGRESS = wos.PROMOTION_STATUS_EXAM_IN_PROGRESS
PROMOTION_STATUS_COOLDOWN = wos.PROMOTION_STATUS_COOLDOWN
PROMOTION_STATUS_PENDING_HRD_APPROVAL = wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL

WorkOfficeAntiCheatError = wos.WorkOfficeAntiCheatError

EXAM_MODE_ADVANCED_QUIZ = "advanced_quiz"
EXAM_MODE_VAULT_DEFENSE = "vault_defense"
EXAM_MODE_RAPID_VALIDATION = "rapid_validation"

ALL_EXAM_MODES: Tuple[str, ...] = (
    EXAM_MODE_ADVANCED_QUIZ,
    EXAM_MODE_VAULT_DEFENSE,
    EXAM_MODE_RAPID_VALIDATION,
)

RAPID_SUBVARIANT_MOVING_TARGET = "moving_target"
RAPID_SUBVARIANT_NUMBER_SEQUENCE = "number_sequence"
RAPID_SUBVARIANTS: Tuple[str, ...] = (
    RAPID_SUBVARIANT_MOVING_TARGET,
    RAPID_SUBVARIANT_NUMBER_SEQUENCE,
)

# Mode 1: advanced_quiz
ADV_QUIZ_JUNIOR_COUNT = 3
ADV_QUIZ_JUNIOR_PASS_MIN = 2
ADV_QUIZ_JUNIOR_SECONDS = 90

ADV_QUIZ_SENIOR_COUNT = 4
ADV_QUIZ_SENIOR_PASS_MIN = 3
ADV_QUIZ_SENIOR_SECONDS = 120

# Mode 2: vault_defense
VAULT_DEFENSE_LANES = 3
VAULT_DEFENSE_ROWS = 4
VAULT_DEFENSE_MIN_STAGES = wos.MIN_VAULT_DEFENSE_STAGES
VAULT_DEFENSE_MAX_STAGES = wos.MAX_VAULT_DEFENSE_STAGES
VAULT_DEFENSE_JUNIOR_STAGES = wos.DEFAULT_VAULT_DEFENSE_JUNIOR_STAGES
VAULT_DEFENSE_SENIOR_STAGES = wos.DEFAULT_VAULT_DEFENSE_SENIOR_STAGES
VAULT_DEFENSE_WAVES_PER_STAGE = 3
VAULT_DEFENSE_MAX_HP = 10
VAULT_DEFENSE_AP_PER_TURN = 2
VAULT_DEFENSE_JUNIOR_SECONDS = 300
VAULT_DEFENSE_SENIOR_SECONDS = 420
VAULT_DEFENSE_EXTRA_STAGE_SECONDS = 90
VAULT_DEFENSE_MIN_SECONDS = 180
VAULT_DEFENSE_MAX_TURNS_PER_STAGE = 20

DEFENDER_SENTINEL = "sentinel"
DEFENDER_BARRIER = "barrier"
DEFENDER_RAILGUN = "railgun"
DEFENDER_AEGIS = "aegis"
ALL_DEFENDER_UNITS: Tuple[str, ...] = (
    DEFENDER_SENTINEL,
    DEFENDER_BARRIER,
    DEFENDER_RAILGUN,
    DEFENDER_AEGIS,
)

SENTINEL_MAX_HP = 2
SENTINEL_DAMAGE = 2
BARRIER_MAX_HP = 5
RAILGUN_MAX_HP = 2
RAILGUN_DAMAGE = 2
RAILGUN_AP_COST = 2
AEGIS_MAX_HP = 4
AEGIS_DAMAGE = 1
AEGIS_AP_COST = 1
STRIKE_DAMAGE = 3
REPAIR_AMOUNT = 3

DEFENDER_SPECS: Dict[str, Dict[str, Any]] = {
    DEFENDER_SENTINEL: {"ap_cost": 1, "max_hp": SENTINEL_MAX_HP, "dmg": SENTINEL_DAMAGE, "piercing": False},
    DEFENDER_BARRIER: {"ap_cost": 1, "max_hp": BARRIER_MAX_HP, "dmg": 0, "piercing": False},
    DEFENDER_RAILGUN: {"ap_cost": RAILGUN_AP_COST, "max_hp": RAILGUN_MAX_HP, "dmg": RAILGUN_DAMAGE, "piercing": True},
    DEFENDER_AEGIS: {"ap_cost": AEGIS_AP_COST, "max_hp": AEGIS_MAX_HP, "dmg": AEGIS_DAMAGE, "piercing": False},
}

ENEMY_INTRUDER = "intruder"
ENEMY_BREAKER = "breaker"
ENEMY_JUGGERNAUT = "juggernaut"
ALL_ENEMY_KINDS: Tuple[str, ...] = (ENEMY_INTRUDER, ENEMY_BREAKER, ENEMY_JUGGERNAUT)

# Mode 3: rapid_validation
RAPID_MIN_CLICK_INTERVAL_MS = 80
RAPID_MAX_FAST_CLICKS = 2

MOVING_TARGET_JUNIOR_GRID = 4
MOVING_TARGET_JUNIOR_STEPS = 8
MOVING_TARGET_SENIOR_GRID = 5
MOVING_TARGET_SENIOR_STEPS = 10
MOVING_TARGET_SECONDS = 45
MOVING_TARGET_MAX_MISSES = 2

NUMBER_SEQ_JUNIOR_ROWS = 3
NUMBER_SEQ_JUNIOR_COLS = 4  # 1..12
NUMBER_SEQ_JUNIOR_SECONDS = 45
NUMBER_SEQ_SENIOR_ROWS = 4
NUMBER_SEQ_SENIOR_COLS = 4  # 1..16
NUMBER_SEQ_SENIOR_SECONDS = 55


# ═══════════════════════════════════════════════════════════════
# UTILITAS WAKTU WIB PRESISI TINGGI & NONCE
# ═══════════════════════════════════════════════════════════════

def _format_wib_precise_iso(dt: datetime) -> str:
    """Format timestamp WIB dengan presisi mikrodetik (untuk anti-cheat < 80 ms)."""
    return dt.astimezone(wos.WIB_TZ).isoformat(timespec="microseconds")


def _parse_wib_iso(iso_str: str) -> datetime:
    if type(iso_str) is not str or not iso_str.strip():
        raise wos.WorkOfficeStorageError("Timestamp ujian promosi tidak valid.")
    try:
        dt = datetime.fromisoformat(iso_str)
    except ValueError as exc:
        raise wos.WorkOfficeStorageError("Format timestamp ujian promosi rusak.") from exc
    if dt.tzinfo is None:
        return dt.replace(tzinfo=wos.WIB_TZ)
    return dt.astimezone(wos.WIB_TZ)


def _elapsed_ms(start_dt: datetime, end_dt: datetime) -> float:
    return (end_dt - start_dt).total_seconds() * 1000.0


def _compute_cooldown_until_wib(now_dt: datetime, cooldown_days: int) -> str:
    return (now_dt.astimezone(wos.WIB_TZ).date() + timedelta(days=cooldown_days)).strftime("%Y-%m-%d")


def _new_nonce() -> str:
    return secrets.token_hex(16)


def _verify_nonce(provided: Any, expected: Any) -> bool:
    if type(provided) is not str or type(expected) is not str:
        return False
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided, expected)


def _get_rng(rng: Optional[Any]) -> Any:
    return rng if rng is not None else secrets.SystemRandom()


def _is_senior_promotion(rule: Mapping[str, Any]) -> bool:
    target = str(rule.get("target_tier") or "")
    required_exams = int(rule.get("required_exams") or 1)
    return target.startswith("senior_") or required_exams >= 2


def _fmt_rp(amount: int) -> str:
    return wos._fmt_rp(amount)


# ═══════════════════════════════════════════════════════════════
# SANITASI KETAT ALLOWLIST (ZERO SECRET LEAKAGE)
# ═══════════════════════════════════════════════════════════════

def _sanitize_current_exam(current: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(current, Mapping):
        return None
    mode = current.get("mode")
    if mode == EXAM_MODE_ADVANCED_QUIZ:
        questions = current.get("questions") or []
        return {
            "exam_id": current.get("exam_id"),
            "mode": EXAM_MODE_ADVANCED_QUIZ,
            "nonce": current.get("nonce"),
            "started_at_wib": current.get("started_at_wib"),
            "deadline_at_wib": current.get("deadline_at_wib"),
            "time_limit_seconds": int(current.get("time_limit_seconds") or 0),
            "pass_min": int(current.get("pass_min") or 0),
            "total_questions": len(questions),
            "questions": [wos._sanitize_question(q) for q in questions],
        }
    if mode == EXAM_MODE_VAULT_DEFENSE:
        stage = int(current.get("stage") or 1)
        wave_schedule = current.get("wave_schedule") or {}
        stage_waves = wave_schedule.get(str(stage)) or []
        enemies = current.get("active_enemies") or []
        defenders = current.get("defenders") or []
        return {
            "exam_id": current.get("exam_id"),
            "mode": EXAM_MODE_VAULT_DEFENSE,
            "nonce": current.get("nonce"),
            "step_index": int(current.get("step_index") or 0),
            "started_at_wib": current.get("started_at_wib"),
            "deadline_at_wib": current.get("deadline_at_wib"),
            "time_limit_seconds": int(current.get("time_limit_seconds") or 0),
            "stage": stage,
            "total_stages": int(current.get("total_stages") or 0),
            "turn": int(current.get("turn") or 1),
            "max_turns_per_stage": int(current.get("max_turns_per_stage") or VAULT_DEFENSE_MAX_TURNS_PER_STAGE),
            "vault_hp": int(current.get("vault_hp") or 0),
            "max_vault_hp": int(current.get("max_vault_hp") or VAULT_DEFENSE_MAX_HP),
            "ap_per_turn": int(current.get("ap_per_turn") or VAULT_DEFENSE_AP_PER_TURN),
            "grid_lanes": int(current.get("grid_lanes") or VAULT_DEFENSE_LANES),
            "grid_rows": int(current.get("grid_rows") or VAULT_DEFENSE_ROWS),
            "active_enemies": [
                {
                    "id": e.get("id"),
                    "kind": e.get("kind"),
                    "lane": int(e.get("lane", 0)),
                    "row": int(e.get("row", 0)),
                    "hp": int(e.get("hp", 0)),
                    "dmg": int(e.get("dmg", 1)),
                }
                for e in enemies
                if isinstance(e, Mapping)
            ],
            "defenders": [
                {
                    "id": d.get("id"),
                    "kind": d.get("kind"),
                    "lane": int(d.get("lane", 0)),
                    "row": int(d.get("row", 0)),
                    "hp": int(d.get("hp", 0)),
                }
                for d in defenders
                if isinstance(d, Mapping)
            ],
            "remaining_waves_in_stage": len(stage_waves),
            "repair_used_in_stage": bool(current.get("repair_used_in_stage", False)),
            "last_turn_log": list(current.get("last_turn_log") or []),
        }
    if mode == EXAM_MODE_RAPID_VALIDATION:
        subvariant = current.get("subvariant")
        if subvariant == RAPID_SUBVARIANT_MOVING_TARGET:
            cells = current.get("cells") or []
            return {
                "exam_id": current.get("exam_id"),
                "mode": EXAM_MODE_RAPID_VALIDATION,
                "subvariant": RAPID_SUBVARIANT_MOVING_TARGET,
                "nonce": current.get("nonce"),
                "step_index": int(current.get("step_index") or 0),
                "total_steps": int(current.get("total_steps") or 0),
                "started_at_wib": current.get("started_at_wib"),
                "deadline_at_wib": current.get("deadline_at_wib"),
                "time_limit_seconds": int(current.get("time_limit_seconds") or 0),
                "grid_size": int(current.get("grid_size") or 0),
                "misses": int(current.get("misses") or 0),
                "max_misses": int(current.get("max_misses") or MOVING_TARGET_MAX_MISSES),
                "cells": [
                    {
                        "row": int(c.get("row", 0)),
                        "col": int(c.get("col", 0)),
                        "label": str(c.get("label") or ""),
                    }
                    for c in cells
                    if isinstance(c, Mapping)
                ],
            }
        if subvariant == RAPID_SUBVARIANT_NUMBER_SEQUENCE:
            numbers = current.get("numbers") or []
            return {
                "exam_id": current.get("exam_id"),
                "mode": EXAM_MODE_RAPID_VALIDATION,
                "subvariant": RAPID_SUBVARIANT_NUMBER_SEQUENCE,
                "nonce": current.get("nonce"),
                "step_index": int(current.get("step_index") or 0),
                "total_steps": int(current.get("total_steps") or 0),
                "started_at_wib": current.get("started_at_wib"),
                "deadline_at_wib": current.get("deadline_at_wib"),
                "time_limit_seconds": int(current.get("time_limit_seconds") or 0),
                "grid_rows": int(current.get("grid_rows") or 0),
                "grid_cols": int(current.get("grid_cols") or 0),
                "numbers": [int(n) for n in numbers],
            }
    return None


def sanitize_promotion_exam(exam_data: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """Sanitasi objek `promotion_exam` memakai allowlist ketat (tanpa field rahasia server)."""
    if not isinstance(exam_data, Mapping):
        return None
    completed = exam_data.get("completed_modes") or []
    sanitized_completed: List[Dict[str, Any]] = []
    for entry in completed:
        if isinstance(entry, Mapping):
            sanitized_completed.append({
                "exam_id": entry.get("exam_id"),
                "mode": entry.get("mode"),
                "subvariant": entry.get("subvariant"),
                "passed": bool(entry.get("passed", False)),
                "score": entry.get("score"),
                "finished_at_wib": entry.get("finished_at_wib"),
            })
    return {
        "target_tier": exam_data.get("target_tier"),
        "is_senior_track": bool(exam_data.get("is_senior_track", False)),
        "required_exams": int(exam_data.get("required_exams") or 0),
        "planned_modes": [str(m) for m in (exam_data.get("planned_modes") or [])],
        "current_exam_index": int(exam_data.get("current_exam_index") or 0),
        "awaiting_next_exam": bool(exam_data.get("awaiting_next_exam", False)),
        "completed_modes": sanitized_completed,
        "overall_passed": exam_data.get("overall_passed"),
        "failure_reason": exam_data.get("failure_reason"),
        "started_at_wib": exam_data.get("started_at_wib"),
        "finished_at_wib": exam_data.get("finished_at_wib"),
        "current_exam": _sanitize_current_exam(exam_data.get("current_exam")),
    }


# ═══════════════════════════════════════════════════════════════
# EVALUASI KELAYAKAN PROMOSI
# ═══════════════════════════════════════════════════════════════

def compute_worker_shift_stats_unlocked(state: Mapping[str, Any], worker_id: str) -> Dict[str, Any]:
    emp = state["employees"].get(worker_id) or {}
    total_completed = int(emp.get("total_shifts_completed", 0))
    scores: List[float] = []
    shifts = state.get("shifts") or {}
    for sh in shifts.values():
        if not isinstance(sh, Mapping):
            continue
        if sh.get("worker_id") != worker_id:
            continue
        if sh.get("status") != wos.SHIFT_STATUS_COMPLETED:
            continue
        acc = sh.get("accuracy_score")
        if isinstance(acc, (int, float)) and not isinstance(acc, bool):
            scores.append(float(acc))
    avg_accuracy_pct = round(sum(scores) / len(scores), 2) if scores else 0.0
    return {
        "total_shifts_completed": total_completed,
        "scored_shifts_count": len(scores),
        "avg_accuracy_pct": avg_accuracy_pct,
    }


def _handle_exam_passed_unlocked(
    state: Dict[str, Any],
    emp: Dict[str, Any],
    summary: Dict[str, Any],
    now_dt: datetime,
) -> Dict[str, Any]:
    exam_state = emp["promotion_exam"]
    now_iso = _format_wib_precise_iso(now_dt)
    summary_record = {
        "exam_id": summary.get("exam_id"),
        "mode": summary.get("mode"),
        "subvariant": summary.get("subvariant"),
        "passed": True,
        "score": summary.get("score"),
        "finished_at_wib": now_iso,
    }
    exam_state.setdefault("completed_modes", []).append(summary_record)
    exam_state["current_exam"] = None

    required = int(exam_state.get("required_exams") or 1)
    next_idx = int(exam_state.get("current_exam_index") or 0) + 1
    wid = str(emp["worker_id"])

    if next_idx < required:
        exam_state["current_exam_index"] = next_idx
        exam_state["awaiting_next_exam"] = True
        emp["promotion_status"] = PROMOTION_STATUS_EXAM_IN_PROGRESS
        wos._append_audit(
            state,
            event="PROMOTION_EXAM_STAGE_PASSED",
            actor=wid,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "target_tier": emp.get("promotion_target_tier"),
                "mode": summary.get("mode"),
                "subvariant": summary.get("subvariant"),
                "completed_count": len(exam_state["completed_modes"]),
                "required_exams": required,
            },
        )
        return {
            "exam_passed": True,
            "all_exams_passed": False,
            "awaiting_next_exam": True,
            "promotion_status": emp["promotion_status"],
        }

    exam_state["current_exam_index"] = required
    exam_state["awaiting_next_exam"] = False
    exam_state["overall_passed"] = True
    exam_state["failure_reason"] = None
    exam_state["finished_at_wib"] = now_iso
    emp["promotion_status"] = PROMOTION_STATUS_PENDING_HRD_APPROVAL
    emp["promotion_cooldown_until"] = None
    wos._append_audit(
        state,
        event="PROMOTION_EXAM_PASSED",
        actor=wid,
        worker_id=wid,
        now_dt=now_dt,
        details={
            "target_tier": emp.get("promotion_target_tier"),
            "completed_modes": [c.get("mode") for c in exam_state["completed_modes"]],
            "required_exams": required,
        },
    )
    return {
        "exam_passed": True,
        "all_exams_passed": True,
        "awaiting_next_exam": False,
        "promotion_status": emp["promotion_status"],
    }


def _handle_exam_failed_unlocked(
    state: Dict[str, Any],
    emp: Dict[str, Any],
    reason: str,
    now_dt: datetime,
    *,
    details: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = state["config"]
    cooldown_days = int(cfg.get("promotion_cooldown_days", 2))
    cooldown_until = _compute_cooldown_until_wib(now_dt, cooldown_days)
    now_iso = _format_wib_precise_iso(now_dt)

    exam_state = emp.get("promotion_exam")
    failed_mode = None
    failed_subvariant = None
    if isinstance(exam_state, dict):
        cur = exam_state.get("current_exam")
        if isinstance(cur, Mapping):
            failed_mode = cur.get("mode")
            failed_subvariant = cur.get("subvariant")
        exam_state["current_exam"] = None
        exam_state["awaiting_next_exam"] = False
        exam_state["overall_passed"] = False
        exam_state["failure_reason"] = reason
        exam_state["finished_at_wib"] = now_iso

    emp["promotion_status"] = PROMOTION_STATUS_COOLDOWN
    emp["promotion_cooldown_until"] = cooldown_until

    audit_details: Dict[str, Any] = {
        "target_tier": emp.get("promotion_target_tier"),
        "mode": failed_mode,
        "subvariant": failed_subvariant,
        "reason": reason,
        "promotion_cooldown_until": cooldown_until,
    }
    if details:
        audit_details.update(dict(details))
    wid = str(emp["worker_id"])
    wos._append_audit(
        state,
        event="PROMOTION_EXAM_FAILED",
        actor=wid,
        worker_id=wid,
        now_dt=now_dt,
        details=audit_details,
    )
    return {
        "exam_passed": False,
        "all_exams_passed": False,
        "promotion_status": emp["promotion_status"],
        "promotion_cooldown_until": cooldown_until,
        "failure_reason": reason,
    }


def evaluate_promotion_eligibility_unlocked(
    state: Dict[str, Any],
    worker_id: str,
    *,
    now_dt: datetime,
) -> Dict[str, Any]:
    """Evaluasi kelayakan & rekonsiliasi timeout/cooldown tanpa mengambil lock."""
    emp = state["employees"].get(worker_id)
    if emp is None:
        raise wos.WorkOfficeStateError(f"Profil karyawan '{worker_id}' tidak ditemukan.")

    wos._ensure_employee_promotion_fields(emp)
    cfg = state["config"]
    stats = compute_worker_shift_stats_unlocked(state, worker_id)
    today_wib = wos._format_wib_date(now_dt)
    current_tier = emp.get("tier_id")
    promo_rules = cfg.get("promotion_rules") or {}
    rule = promo_rules.get(current_tier) if isinstance(current_tier, str) else None
    hrd_slot_locked = bool(cfg.get("hrd_slot_locked", True))

    if emp.get("status") != wos.STATUS_PERMANENT:
        return {
            "worker_id": worker_id,
            "status": emp.get("status"),
            "tier_id": current_tier,
            "promotion_status": emp["promotion_status"],
            "promotion_target_tier": emp.get("promotion_target_tier"),
            "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
            "eligible": False,
            "manual_admin_only": False,
            "hrd_slot_locked": hrd_slot_locked,
            "stats": stats,
            "rule": copy.deepcopy(rule) if isinstance(rule, Mapping) else None,
            "state_changed": False,
        }

    if not isinstance(rule, Mapping):
        return {
            "worker_id": worker_id,
            "status": emp.get("status"),
            "tier_id": current_tier,
            "promotion_status": emp["promotion_status"],
            "promotion_target_tier": emp.get("promotion_target_tier"),
            "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
            "eligible": False,
            "manual_admin_only": False,
            "hrd_slot_locked": hrd_slot_locked,
            "stats": stats,
            "rule": None,
            "state_changed": False,
        }

    if rule.get("manual_admin_only"):
        return {
            "worker_id": worker_id,
            "status": emp.get("status"),
            "tier_id": current_tier,
            "promotion_status": emp["promotion_status"],
            "promotion_target_tier": rule.get("target_tier"),
            "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
            "eligible": False,
            "manual_admin_only": True,
            "hrd_slot_locked": hrd_slot_locked,
            "stats": stats,
            "rule": copy.deepcopy(rule),
            "state_changed": False,
        }

    state_changed = False
    p_status = emp["promotion_status"]

    if p_status == PROMOTION_STATUS_PENDING_HRD_APPROVAL:
        return {
            "worker_id": worker_id,
            "status": emp.get("status"),
            "tier_id": current_tier,
            "promotion_status": p_status,
            "promotion_target_tier": emp.get("promotion_target_tier"),
            "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
            "eligible": False,
            "manual_admin_only": False,
            "hrd_slot_locked": hrd_slot_locked,
            "stats": stats,
            "rule": copy.deepcopy(rule),
            "state_changed": False,
        }

    if p_status == PROMOTION_STATUS_EXAM_IN_PROGRESS:
        exam_state = emp.get("promotion_exam")
        cur_exam = exam_state.get("current_exam") if isinstance(exam_state, Mapping) else None
        if isinstance(cur_exam, Mapping) and cur_exam.get("deadline_at_wib"):
            deadline_dt = _parse_wib_iso(str(cur_exam["deadline_at_wib"]))
            if now_dt > deadline_dt:
                _handle_exam_failed_unlocked(
                    state,
                    emp,
                    "timeout",
                    now_dt,
                    details={"detected_during": "eligibility_eval"},
                )
                state_changed = True
        if not state_changed:
            return {
                "worker_id": worker_id,
                "status": emp.get("status"),
                "tier_id": current_tier,
                "promotion_status": emp["promotion_status"],
                "promotion_target_tier": emp.get("promotion_target_tier"),
                "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
                "eligible": False,
                "manual_admin_only": False,
                "hrd_slot_locked": hrd_slot_locked,
                "stats": stats,
                "rule": copy.deepcopy(rule),
                "state_changed": False,
            }

    p_status = emp["promotion_status"]
    if p_status == PROMOTION_STATUS_COOLDOWN:
        cooldown_until = emp.get("promotion_cooldown_until")
        if cooldown_until and today_wib < str(cooldown_until):
            return {
                "worker_id": worker_id,
                "status": emp.get("status"),
                "tier_id": current_tier,
                "promotion_status": p_status,
                "promotion_target_tier": emp.get("promotion_target_tier"),
                "promotion_cooldown_until": cooldown_until,
                "eligible": False,
                "manual_admin_only": False,
                "hrd_slot_locked": hrd_slot_locked,
                "stats": stats,
                "rule": copy.deepcopy(rule),
                "state_changed": state_changed,
            }
        emp["promotion_cooldown_until"] = None
        emp["promotion_exam"] = None
        p_status = PROMOTION_STATUS_NONE
        emp["promotion_status"] = PROMOTION_STATUS_NONE
        state_changed = True

    min_shifts = int(rule["min_shifts_completed"])
    min_acc = int(rule["min_avg_accuracy_pct"])
    meets_shifts = stats["total_shifts_completed"] >= min_shifts
    meets_acc = (min_acc == 0) or (
        stats["scored_shifts_count"] > 0 and stats["avg_accuracy_pct"] >= min_acc
    )
    is_eligible = meets_shifts and meets_acc
    target_tier = str(rule["target_tier"])

    if is_eligible:
        was_eligible = emp["promotion_status"] == PROMOTION_STATUS_ELIGIBLE
        emp["promotion_status"] = PROMOTION_STATUS_ELIGIBLE
        emp["promotion_target_tier"] = target_tier
        if not was_eligible:
            state_changed = True
            wos._append_audit(
                state,
                event="PROMOTION_ELIGIBLE",
                actor="system",
                worker_id=worker_id,
                now_dt=now_dt,
                details={
                    "from_tier": current_tier,
                    "target_tier": target_tier,
                    "total_shifts_completed": stats["total_shifts_completed"],
                    "avg_accuracy_pct": stats["avg_accuracy_pct"],
                    "required_exams": int(rule["required_exams"]),
                },
            )
    else:
        if emp["promotion_status"] == PROMOTION_STATUS_ELIGIBLE:
            emp["promotion_status"] = PROMOTION_STATUS_NONE
            emp["promotion_target_tier"] = None
            state_changed = True
        elif p_status == PROMOTION_STATUS_NONE:
            emp["promotion_target_tier"] = None

    return {
        "worker_id": worker_id,
        "status": emp.get("status"),
        "tier_id": current_tier,
        "promotion_status": emp["promotion_status"],
        "promotion_target_tier": emp.get("promotion_target_tier"),
        "promotion_cooldown_until": emp.get("promotion_cooldown_until"),
        "eligible": is_eligible,
        "manual_admin_only": False,
        "hrd_slot_locked": hrd_slot_locked,
        "stats": stats,
        "rule": copy.deepcopy(rule),
        "state_changed": state_changed,
    }


def evaluate_promotion_eligibility(
    worker_id: str,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Evaluasi & persist kelayakan promosi karyawan (aman dipanggil berulang)."""
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    now_dt = wos._now_wib(now)
    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        report = evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)
        if report["state_changed"]:
            wos._save_unlocked(path, state)
        emp = state["employees"][wid]
        report["employee"] = wos._sanitize_employee(emp)
        return report


def get_promotion_status(
    worker_id: str,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Ambil ringkasan status promosi ter-sanitasi beserta progres & sesi ujian aktif."""
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    now_dt = wos._now_wib(now)
    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        report = evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)
        if report["state_changed"]:
            wos._save_unlocked(path, state)
        emp = state["employees"][wid]
        return {
            "worker_id": wid,
            "status": emp.get("status"),
            "tier_id": emp.get("tier_id"),
            "role_group": emp.get("role_group"),
            "daily_salary_rp": emp.get("daily_salary_rp"),
            "promotion_status": report["promotion_status"],
            "promotion_target_tier": report["promotion_target_tier"],
            "promotion_cooldown_until": report["promotion_cooldown_until"],
            "eligible": report["eligible"],
            "manual_admin_only": report["manual_admin_only"],
            "hrd_slot_locked": report["hrd_slot_locked"],
            "stats": report["stats"],
            "rule": report["rule"],
            "promotion_exam": sanitize_promotion_exam(emp.get("promotion_exam")),
        }


# ═══════════════════════════════════════════════════════════════
# MODE 1: ADVANCED QUIZ (SOAL ANALISIS PARAMETRIK ACAK)
# ═══════════════════════════════════════════════════════════════

def _gen_adv_net_margin(q_id: str, rng: Any, is_senior: bool) -> Dict[str, Any]:
    if is_senior:
        revenue = rng.randint(25, 80) * 100_000
        cogs = rng.randint(8, 22) * 100_000
        opex = rng.randint(3, 10) * 100_000
        tax_pct = rng.choice((10, 12, 15, 20))
        ebt = revenue - cogs - opex
        tax_rp = (ebt * tax_pct) // 100
        net_rp = ebt - tax_rp
        prompt = (
            f"Analisis laba bersih divisi: pendapatan {_fmt_rp(revenue)}, biaya pokok "
            f"{_fmt_rp(cogs)}, operasional {_fmt_rp(opex)}, dan pajak {tax_pct}% dari laba "
            f"sebelum pajak. Berapa laba bersih akhir?"
        )
        distractors = [
            _fmt_rp(ebt),
            _fmt_rp(net_rp + tax_rp // 2),
            _fmt_rp(max(0, net_rp - 50_000)),
        ]
    else:
        revenue = rng.randint(15, 50) * 100_000
        cost = rng.randint(5, 12) * 100_000
        tax_pct = rng.choice((5, 10, 15))
        gross = revenue - cost
        tax_rp = (gross * tax_pct) // 100
        net_rp = gross - tax_rp
        prompt = (
            f"Pemasukan cabang {_fmt_rp(revenue)}, biaya operasional {_fmt_rp(cost)}, "
            f"dan potongan pajak {tax_pct}% dari laba kotor. Berapa laba bersih?"
        )
        distractors = [
            _fmt_rp(gross),
            _fmt_rp(net_rp + 25_000),
            _fmt_rp(max(0, net_rp - tax_rp)),
        ]
    options, correct_key = wos._build_shuffled_options(_fmt_rp(net_rp), distractors, rng)
    return {
        "id": q_id,
        "category": "advanced_net_margin",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_adv_weighted_accuracy(q_id: str, rng: Any, is_senior: bool) -> Dict[str, Any]:
    if is_senior:
        s1, a1 = rng.randint(4, 10), rng.choice((70, 75, 80, 85))
        s2, a2 = rng.randint(4, 10), rng.choice((85, 90, 95, 100))
        weighted = round((s1 * a1 + s2 * a2) / (s1 + s2), 1)
        correct_label = f"{weighted:.1f}%"
        distractors = [
            f"{round((a1 + a2) / 2, 1):.1f}%",
            f"{round(weighted + 2.5, 1):.1f}%",
            f"{round(max(0.0, weighted - 3.0), 1):.1f}%",
        ]
        prompt = (
            f"Tim menyelesaikan {s1} shift awal dengan akurasi {a1}% dan {s2} shift lanjutan "
            f"dengan akurasi {a2}%. Berapa rata-rata akurasi tertimbang (1 desimal)?"
        )
    else:
        total = rng.choice((10, 20, 25))
        passed = rng.randint(total // 2 + 1, total - 1)
        pct = round((passed / total) * 100.0, 1)
        correct_label = f"{pct:.1f}%"
        distractors = [
            f"{round(((total - passed) / total) * 100.0, 1):.1f}%",
            f"{round(min(100.0, pct + 5.0), 1):.1f}%",
            f"{round(max(0.0, pct - 5.0), 1):.1f}%",
        ]
        prompt = (
            f"Dari {total} dokumen audit, {passed} lolos verifikasi tanpa revisi. "
            f"Berapa persentase tingkat akurasi (1 desimal)?"
        )
    options, correct_key = wos._build_shuffled_options(correct_label, distractors, rng)
    return {
        "id": q_id,
        "category": "advanced_accuracy_analysis",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_adv_payroll_budget(q_id: str, rng: Any, is_senior: bool) -> Dict[str, Any]:
    workers = rng.randint(3, 6) if is_senior else rng.randint(2, 4)
    daily = rng.randint(4, 9) * 50_000
    days = rng.choice((5, 7, 10)) if is_senior else rng.choice((3, 5))
    bonus_pct = rng.choice((10, 15, 20))
    base_total = workers * daily * days
    total_gross = base_total + (base_total * bonus_pct) // 100
    if is_senior:
        tax_pct = rng.choice((5, 10))
        net_disbursed = total_gross - (total_gross * tax_pct) // 100
        correct_label = _fmt_rp(net_disbursed)
        distractors = [
            _fmt_rp(total_gross),
            _fmt_rp(base_total),
            _fmt_rp(net_disbursed + daily),
        ]
        prompt = (
            f"Proyeksi payroll: {workers} karyawan @ {_fmt_rp(daily)}/hari selama {days} hari, "
            f"bonus penuh {bonus_pct}%, dan pajak payroll {tax_pct}%. Total gaji bersih yang "
            f"diterima seluruh karyawan adalah?"
        )
    else:
        correct_label = _fmt_rp(total_gross)
        distractors = [
            _fmt_rp(base_total),
            _fmt_rp(total_gross + daily),
            _fmt_rp(max(0, total_gross - (base_total * 5) // 100)),
        ]
        prompt = (
            f"Kebutuhan kas maksimum: {workers} karyawan @ {_fmt_rp(daily)}/hari selama "
            f"{days} hari dengan bonus akurasi maksimal {bonus_pct}%. Berapa total gaji kotor?"
        )
    options, correct_key = wos._build_shuffled_options(correct_label, distractors, rng)
    return {
        "id": q_id,
        "category": "advanced_payroll_budget",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_adv_variance_reconciliation(q_id: str, rng: Any, is_senior: bool) -> Dict[str, Any]:
    opening = rng.randint(10, 40) * 100_000
    inflow = rng.randint(5, 20) * 100_000
    outflow = rng.randint(4, 15) * 100_000
    expected = opening + inflow - outflow
    err_delta = rng.randint(2, 9) * 25_000
    sign = rng.choice((-1, 1))
    actual = expected + sign * err_delta
    if actual <= 0:
        actual = expected + err_delta
        sign = 1
    diff = abs(actual - expected)
    direction = "surplus" if sign > 0 else "defisit"
    opp = "defisit" if sign > 0 else "surplus"
    correct_label = f"{direction.capitalize()} {_fmt_rp(diff)}"
    distractors = [
        f"{opp.capitalize()} {_fmt_rp(diff)}",
        f"{direction.capitalize()} {_fmt_rp(diff + 25_000)}",
        f"{direction.capitalize()} {_fmt_rp(max(25_000, diff - 25_000))}",
    ]
    prompt = (
        f"Rekonsiliasi kas: saldo awal {_fmt_rp(opening)}, masuk {_fmt_rp(inflow)}, "
        f"keluar {_fmt_rp(outflow)}. Saldo fisik tercatat {_fmt_rp(actual)}. "
        f"Berapa varians kas terhadap buku?"
    )
    if is_senior:
        prompt = "[Senior Audit] " + prompt
    options, correct_key = wos._build_shuffled_options(correct_label, distractors, rng)
    return {
        "id": q_id,
        "category": "advanced_variance_audit",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


def _gen_adv_sla_bottleneck(q_id: str, rng: Any, is_senior: bool) -> Dict[str, Any]:
    docs = rng.randint(6, 12) * 10
    rate_a = rng.choice((10, 15, 20))
    rate_b = rng.choice((10, 15, 20))
    if is_senior:
        combined_rate = rate_a + rate_b
        minutes = (docs * 60) // combined_rate
        correct_label = f"{minutes} menit"
        distractors = [
            f"{minutes + 15} menit",
            f"{max(10, minutes - 15)} menit",
            f"{(docs * 60) // rate_a} menit",
        ]
        prompt = (
            f"Antrean {docs} berkas darurat diproses paralel oleh tim A ({rate_a} berkas/jam) "
            f"dan tim B ({rate_b} berkas/jam). Berapa estimasi waktu penyelesaian total?"
        )
    else:
        hours = docs // rate_a
        remainder = docs % rate_a
        if remainder != 0:
            docs = hours * rate_a
        correct_label = f"{hours} jam"
        distractors = [
            f"{hours + 1} jam",
            f"{max(1, hours - 1)} jam",
            f"{hours + 2} jam",
        ]
        prompt = (
            f"Tersedia {docs} berkas verifikasi dengan kapasitas tim {rate_a} berkas/jam. "
            f"Berapa jam yang dibutuhkan untuk menuntaskan seluruh berkas?"
        )
    options, correct_key = wos._build_shuffled_options(correct_label, distractors, rng)
    return {
        "id": q_id,
        "category": "advanced_sla_capacity",
        "prompt": prompt,
        "options": options,
        "correct_answer": correct_key,
    }


_ADVANCED_QUIZ_GENERATORS = (
    _gen_adv_net_margin,
    _gen_adv_weighted_accuracy,
    _gen_adv_payroll_budget,
    _gen_adv_variance_reconciliation,
    _gen_adv_sla_bottleneck,
)


def _create_advanced_quiz(is_senior: bool, now_dt: datetime, rng: Any) -> Dict[str, Any]:
    count = ADV_QUIZ_SENIOR_COUNT if is_senior else ADV_QUIZ_JUNIOR_COUNT
    pass_min = ADV_QUIZ_SENIOR_PASS_MIN if is_senior else ADV_QUIZ_JUNIOR_PASS_MIN
    limit_sec = ADV_QUIZ_SENIOR_SECONDS if is_senior else ADV_QUIZ_JUNIOR_SECONDS
    chosen = rng.sample(list(_ADVANCED_QUIZ_GENERATORS), count)
    questions = [
        gen(f"aq_{idx}_{uuid.uuid4().hex[:6]}", rng, is_senior)
        for idx, gen in enumerate(chosen, start=1)
    ]
    return {
        "exam_id": f"EXM-AQ-{uuid.uuid4().hex[:10].upper()}",
        "mode": EXAM_MODE_ADVANCED_QUIZ,
        "nonce": _new_nonce(),
        "started_at_wib": _format_wib_precise_iso(now_dt),
        "deadline_at_wib": _format_wib_precise_iso(now_dt + timedelta(seconds=limit_sec)),
        "time_limit_seconds": limit_sec,
        "pass_min": pass_min,
        "questions": questions,
    }


# ═══════════════════════════════════════════════════════════════
# MODE 2: VAULT DEFENSE (TURN-BASED GRID 3 JALUR x 4 BARIS)
# ═══════════════════════════════════════════════════════════════

def compute_vault_defense_time_limit_seconds(total_stages: int, *, is_senior: bool) -> int:
    """Hitung batas waktu Vault Defense dinamis (±90s per stage dari default, min 180s)."""
    stages = wos._validate_strict_int(
        total_stages, "total_stages", VAULT_DEFENSE_MIN_STAGES, VAULT_DEFENSE_MAX_STAGES
    )
    base_stages = VAULT_DEFENSE_SENIOR_STAGES if is_senior else VAULT_DEFENSE_JUNIOR_STAGES
    base_seconds = VAULT_DEFENSE_SENIOR_SECONDS if is_senior else VAULT_DEFENSE_JUNIOR_SECONDS
    return max(
        VAULT_DEFENSE_MIN_SECONDS,
        base_seconds + (stages - base_stages) * VAULT_DEFENSE_EXTRA_STAGE_SECONDS,
    )


def _resolve_vault_defense_total_stages(
    config: Optional[Mapping[str, Any]], *, is_senior: bool
) -> int:
    key = "vault_defense_senior_stages" if is_senior else "vault_defense_junior_stages"
    default_val = VAULT_DEFENSE_SENIOR_STAGES if is_senior else VAULT_DEFENSE_JUNIOR_STAGES
    raw_val = config.get(key, default_val) if isinstance(config, Mapping) else default_val
    return wos._validate_strict_int(raw_val, key, VAULT_DEFENSE_MIN_STAGES, VAULT_DEFENSE_MAX_STAGES)


def _compute_enemy_stats(kind: str, stage: int) -> Tuple[int, int]:
    """Kembalikan `(hp, dmg)` deterministik untuk musuh pada stage tertentu."""
    if kind == ENEMY_JUGGERNAUT:
        return (6 + max(0, stage - 3), 2)
    if kind == ENEMY_BREAKER:
        return (4 + (stage // 2), 2)
    return (2 + (stage // 2), 1)


def _build_vault_wave_schedule(total_stages: int, rng: Any) -> Dict[str, List[List[Dict[str, Any]]]]:
    """Susun gelombang musuh deterministik per stage (tersimpan eksklusif di server)."""
    schedule: Dict[str, List[List[Dict[str, Any]]]] = {}
    for stage in range(1, total_stages + 1):
        waves: List[List[Dict[str, Any]]] = []
        for wave_idx in range(1, VAULT_DEFENSE_WAVES_PER_STAGE + 1):
            if stage <= 2:
                enemy_count = 1 if (stage == 1 and wave_idx == 1) else min(2, 1 + ((stage + wave_idx) % 2))
            elif stage == 3:
                enemy_count = 2 if wave_idx >= 2 else min(2, 1 + ((stage + wave_idx) % 2))
            elif stage == 4:
                enemy_count = 2
            elif stage == 5:
                enemy_count = 3 if wave_idx == VAULT_DEFENSE_WAVES_PER_STAGE else 2
            else:
                enemy_count = 3 if wave_idx >= 2 else 2

            lanes = rng.sample(list(range(VAULT_DEFENSE_LANES)), enemy_count)
            wave_enemies: List[Dict[str, Any]] = []
            for idx, lane in enumerate(lanes, start=1):
                if stage <= 2:
                    is_heavy = (stage >= 2 and wave_idx == VAULT_DEFENSE_WAVES_PER_STAGE and idx == 1)
                    kind = ENEMY_BREAKER if is_heavy else ENEMY_INTRUDER
                elif stage == 3:
                    kind = (
                        ENEMY_JUGGERNAUT
                        if (wave_idx == VAULT_DEFENSE_WAVES_PER_STAGE and idx == 1)
                        else ENEMY_INTRUDER
                    )
                elif stage == 4:
                    if wave_idx == VAULT_DEFENSE_WAVES_PER_STAGE and idx == 1:
                        kind = ENEMY_JUGGERNAUT
                    elif (wave_idx == VAULT_DEFENSE_WAVES_PER_STAGE and idx == 2) or (wave_idx == 2 and idx == 1):
                        kind = ENEMY_BREAKER
                    else:
                        kind = ENEMY_INTRUDER
                else:
                    if wave_idx >= 2 and idx == 1:
                        kind = ENEMY_JUGGERNAUT
                    elif (wave_idx == 1 and idx == 1) or (wave_idx == VAULT_DEFENSE_WAVES_PER_STAGE and idx == 2):
                        kind = ENEMY_BREAKER
                    else:
                        kind = ENEMY_INTRUDER

                hp, dmg = _compute_enemy_stats(kind, stage)
                wave_enemies.append({
                    "id": f"E-S{stage}W{wave_idx}-{idx}-{uuid.uuid4().hex[:4].upper()}",
                    "kind": kind,
                    "lane": lane,
                    "row": VAULT_DEFENSE_ROWS - 1,
                    "hp": hp,
                    "dmg": dmg,
                })
            waves.append(wave_enemies)
        schedule[str(stage)] = waves
    return schedule


def _spawn_next_wave_unlocked(current: Dict[str, Any]) -> int:
    stage_key = str(int(current["stage"]))
    stage_waves = current["wave_schedule"].get(stage_key, [])
    if not stage_waves:
        return 0
    next_wave = stage_waves.pop(0)
    current["active_enemies"].extend(next_wave)
    return len(next_wave)


def _create_vault_defense(
    is_senior: bool,
    now_dt: datetime,
    rng: Any,
    *,
    config: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    total_stages = _resolve_vault_defense_total_stages(config, is_senior=is_senior)
    limit_sec = compute_vault_defense_time_limit_seconds(total_stages, is_senior=is_senior)
    schedule = _build_vault_wave_schedule(total_stages, rng)
    now_iso = _format_wib_precise_iso(now_dt)
    current: Dict[str, Any] = {
        "exam_id": f"EXM-VD-{uuid.uuid4().hex[:10].upper()}",
        "mode": EXAM_MODE_VAULT_DEFENSE,
        "nonce": _new_nonce(),
        "step_index": 0,
        "started_at_wib": now_iso,
        "last_action_at_wib": now_iso,
        "deadline_at_wib": _format_wib_precise_iso(now_dt + timedelta(seconds=limit_sec)),
        "time_limit_seconds": limit_sec,
        "stage": 1,
        "total_stages": total_stages,
        "turn": 1,
        "max_turns_per_stage": VAULT_DEFENSE_MAX_TURNS_PER_STAGE,
        "vault_hp": VAULT_DEFENSE_MAX_HP,
        "max_vault_hp": VAULT_DEFENSE_MAX_HP,
        "ap_per_turn": VAULT_DEFENSE_AP_PER_TURN,
        "grid_lanes": VAULT_DEFENSE_LANES,
        "grid_rows": VAULT_DEFENSE_ROWS,
        "active_enemies": [],
        "defenders": [],
        "wave_schedule": schedule,
        "repair_used_in_stage": False,
        "last_turn_log": ["Stage 1 dimulai. Pertahankan brankas hingga seluruh gelombang selesai."],
    }
    _spawn_next_wave_unlocked(current)
    return current


def _validate_vault_actions(raw_actions: Any, ap_budget: int) -> List[Dict[str, Any]]:
    if not isinstance(raw_actions, list):
        raise wos.WorkOfficeValidationError("actions harus berupa list.")
    validated: List[Dict[str, Any]] = []
    used_ap = 0
    for idx, act in enumerate(raw_actions):
        if not isinstance(act, Mapping):
            raise wos.WorkOfficeValidationError(f"Aksi ke-{idx + 1} harus berupa objek.")
        kind = act.get("type")
        if kind == "pass":
            validated.append({"type": "pass"})
        elif kind == "strike":
            lane = wos._validate_strict_int(act.get("lane"), f"actions[{idx}].lane", 0, VAULT_DEFENSE_LANES - 1)
            used_ap += 1
            validated.append({"type": "strike", "lane": lane})
        elif kind == "deploy":
            unit = act.get("unit")
            if type(unit) is not str or unit not in DEFENDER_SPECS:
                raise wos.WorkOfficeValidationError(f"Unit defender '{unit}' tidak dikenal.")
            lane = wos._validate_strict_int(act.get("lane"), f"actions[{idx}].lane", 0, VAULT_DEFENSE_LANES - 1)
            row = wos._validate_strict_int(act.get("row"), f"actions[{idx}].row", 0, VAULT_DEFENSE_ROWS - 2)
            used_ap += int(DEFENDER_SPECS[unit]["ap_cost"])
            validated.append({"type": "deploy", "unit": unit, "lane": lane, "row": row})
        elif kind == "repair":
            used_ap += 2
            validated.append({"type": "repair"})
        else:
            raise wos.WorkOfficeValidationError(f"Tipe aksi Vault Defense tidak dikenal: '{kind}'.")
    if used_ap > ap_budget:
        raise wos.WorkOfficeValidationError(
            f"Total biaya aksi ({used_ap} AP) melebihi batas giliran ({ap_budget} AP)."
        )
    return validated


# ═══════════════════════════════════════════════════════════════
# MODE 3: RAPID VALIDATION (MOVING TARGET / NUMBER SEQUENCE)
# ═══════════════════════════════════════════════════════════════

def _build_moving_target_cells(
    grid_size: int,
    rng: Any,
    *,
    exclude_pos: Optional[Tuple[int, int]] = None,
) -> Tuple[List[Dict[str, Any]], Tuple[int, int], List[Tuple[int, int]]]:
    all_positions = [(r, c) for r in range(grid_size) for c in range(grid_size)]
    candidates = [pos for pos in all_positions if pos != exclude_pos]
    target = rng.choice(candidates)
    remaining = [pos for pos in all_positions if pos != target]
    anomaly_count = 2 if grid_size >= 5 else 1
    anomalies = rng.sample(remaining, anomaly_count)
    anomaly_set = set(anomalies)
    cells: List[Dict[str, Any]] = []
    for r, c in all_positions:
        if (r, c) == target:
            label = "TARGET"
        elif (r, c) in anomaly_set:
            label = "Anomali"
        else:
            label = "KOSONG"
        cells.append({"row": r, "col": c, "label": label})
    return cells, target, anomalies


def _create_rapid_validation(
    is_senior: bool,
    now_dt: datetime,
    rng: Any,
    *,
    forced_subvariant: Optional[str] = None,
) -> Dict[str, Any]:
    if forced_subvariant is not None:
        if forced_subvariant not in RAPID_SUBVARIANTS:
            raise wos.WorkOfficeValidationError(
                f"Sub-varian rapid_validation tidak dikenal: '{forced_subvariant}'."
            )
        subvariant = forced_subvariant
    else:
        subvariant = rng.choice(RAPID_SUBVARIANTS)
    now_iso = _format_wib_precise_iso(now_dt)
    if subvariant == RAPID_SUBVARIANT_MOVING_TARGET:
        grid_size = MOVING_TARGET_SENIOR_GRID if is_senior else MOVING_TARGET_JUNIOR_GRID
        total_steps = MOVING_TARGET_SENIOR_STEPS if is_senior else MOVING_TARGET_JUNIOR_STEPS
        limit_sec = MOVING_TARGET_SECONDS
        cells, target, anomalies = _build_moving_target_cells(grid_size, rng)
        return {
            "exam_id": f"EXM-RV-{uuid.uuid4().hex[:10].upper()}",
            "mode": EXAM_MODE_RAPID_VALIDATION,
            "subvariant": RAPID_SUBVARIANT_MOVING_TARGET,
            "nonce": _new_nonce(),
            "step_index": 0,
            "total_steps": total_steps,
            "started_at_wib": now_iso,
            "last_action_at_wib": now_iso,
            "deadline_at_wib": _format_wib_precise_iso(now_dt + timedelta(seconds=limit_sec)),
            "time_limit_seconds": limit_sec,
            "grid_size": grid_size,
            "misses": 0,
            "max_misses": MOVING_TARGET_MAX_MISSES,
            "cells": cells,
            "server_target": list(target),
            "server_anomalies": [list(a) for a in anomalies],
            "click_intervals_ms": [],
            "fast_click_count": 0,
        }

    # subvariant == RAPID_SUBVARIANT_NUMBER_SEQUENCE
    rows = NUMBER_SEQ_SENIOR_ROWS if is_senior else NUMBER_SEQ_JUNIOR_ROWS
    cols = NUMBER_SEQ_SENIOR_COLS if is_senior else NUMBER_SEQ_JUNIOR_COLS
    limit_sec = NUMBER_SEQ_SENIOR_SECONDS if is_senior else NUMBER_SEQ_JUNIOR_SECONDS
    total_steps = rows * cols
    numbers = list(range(1, total_steps + 1))
    rng.shuffle(numbers)
    expected_idx = numbers.index(1)
    return {
        "exam_id": f"EXM-RV-{uuid.uuid4().hex[:10].upper()}",
        "mode": EXAM_MODE_RAPID_VALIDATION,
        "subvariant": RAPID_SUBVARIANT_NUMBER_SEQUENCE,
        "nonce": _new_nonce(),
        "step_index": 0,
        "total_steps": total_steps,
        "started_at_wib": now_iso,
        "last_action_at_wib": now_iso,
        "deadline_at_wib": _format_wib_precise_iso(now_dt + timedelta(seconds=limit_sec)),
        "time_limit_seconds": limit_sec,
        "grid_rows": rows,
        "grid_cols": cols,
        "numbers": numbers,
        "server_expected_number": 1,
        "server_expected_cell_index": expected_idx,
        "click_intervals_ms": [],
        "fast_click_count": 0,
    }


def _create_exam_instance(
    mode: str,
    *,
    is_senior: bool,
    now_dt: datetime,
    rng: Any,
    forced_rapid_variant: Optional[str] = None,
    config: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    if mode == EXAM_MODE_ADVANCED_QUIZ:
        return _create_advanced_quiz(is_senior, now_dt, rng)
    if mode == EXAM_MODE_VAULT_DEFENSE:
        return _create_vault_defense(is_senior, now_dt, rng, config=config)
    if mode == EXAM_MODE_RAPID_VALIDATION:
        return _create_rapid_validation(
            is_senior, now_dt, rng, forced_subvariant=forced_rapid_variant
        )
    raise wos.WorkOfficeValidationError(f"Mode ujian promosi tidak dikenal: '{mode}'.")


# ═══════════════════════════════════════════════════════════════
# API PUBLIK UJIAN PROMOSI (UNTUK TAHAP 4B UI)
# ═══════════════════════════════════════════════════════════════

def start_promotion_exam(
    worker_id: str,
    *,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
    rng: Optional[Any] = None,
) -> Dict[str, Any]:
    """Mulai atau lanjutkan sesi ujian promosi acak karyawan secara idempoten."""
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    now_dt = wos._now_wib(now)
    generator_rng = _get_rng(rng)

    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        report = evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)
        emp = state["employees"][wid]
        p_status = emp["promotion_status"]

        if report["manual_admin_only"]:
            raise wos.WorkOfficeStateError(
                "Promosi dari tier ini khusus pengangkatan manual Admin dan tidak menggunakan ujian."
            )

        if p_status == PROMOTION_STATUS_ELIGIBLE:
            rule = report["rule"]
            required_exams = int(rule["required_exams"])
            is_senior = _is_senior_promotion(rule)
            planned_modes = generator_rng.sample(list(ALL_EXAM_MODES), required_exams)
            first_exam = _create_exam_instance(
                planned_modes[0],
                is_senior=is_senior,
                now_dt=now_dt,
                rng=generator_rng,
                config=state["config"],
            )
            emp["promotion_exam"] = {
                "target_tier": str(rule["target_tier"]),
                "is_senior_track": is_senior,
                "required_exams": required_exams,
                "planned_modes": planned_modes,
                "current_exam_index": 0,
                "awaiting_next_exam": False,
                "completed_modes": [],
                "overall_passed": None,
                "failure_reason": None,
                "started_at_wib": _format_wib_precise_iso(now_dt),
                "finished_at_wib": None,
                "current_exam": first_exam,
            }
            emp["promotion_status"] = PROMOTION_STATUS_EXAM_IN_PROGRESS
            wos._append_audit(
                state,
                event="PROMOTION_EXAM_STARTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={
                    "target_tier": str(rule["target_tier"]),
                    "mode": first_exam["mode"],
                    "subvariant": first_exam.get("subvariant"),
                    "exam_index": 0,
                    "required_exams": required_exams,
                    "planned_modes": list(planned_modes),
                },
            )
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "promotion_status": emp["promotion_status"],
                "promotion_exam": sanitize_promotion_exam(emp["promotion_exam"]),
                "resumed": False,
            }

        if p_status == PROMOTION_STATUS_EXAM_IN_PROGRESS:
            exam_state = emp.get("promotion_exam")
            if not isinstance(exam_state, dict):
                raise wos.WorkOfficeStorageError("State promotion_exam tidak valid.")
            if exam_state.get("awaiting_next_exam") and exam_state.get("current_exam") is None:
                idx = int(exam_state.get("current_exam_index") or 0)
                planned = exam_state.get("planned_modes") or []
                if idx >= len(planned):
                    raise wos.WorkOfficeStorageError("Indeks planned_modes ujian promosi tidak konsisten.")
                next_mode = str(planned[idx])
                is_senior = bool(exam_state.get("is_senior_track", False))
                next_exam = _create_exam_instance(
                    next_mode,
                    is_senior=is_senior,
                    now_dt=now_dt,
                    rng=generator_rng,
                    config=state["config"],
                )
                exam_state["current_exam"] = next_exam
                exam_state["awaiting_next_exam"] = False
                wos._append_audit(
                    state,
                    event="PROMOTION_EXAM_STARTED",
                    actor=wid,
                    worker_id=wid,
                    now_dt=now_dt,
                    details={
                        "target_tier": emp.get("promotion_target_tier"),
                        "mode": next_exam["mode"],
                        "subvariant": next_exam.get("subvariant"),
                        "exam_index": idx,
                        "required_exams": int(exam_state.get("required_exams") or 1),
                    },
                )
                wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "promotion_status": emp["promotion_status"],
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                    "resumed": False,
                }
            if isinstance(exam_state.get("current_exam"), Mapping):
                if report["state_changed"]:
                    wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "promotion_status": emp["promotion_status"],
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                    "resumed": True,
                }

        if report["state_changed"]:
            wos._save_unlocked(path, state)
        if p_status == PROMOTION_STATUS_COOLDOWN:
            raise wos.WorkOfficeStateError(
                f"Karyawan sedang cooldown promosi hingga {emp.get('promotion_cooldown_until')} (WIB)."
            )
        raise wos.WorkOfficeStateError(
            f"Tidak dapat memulai ujian promosi pada status '{p_status}'."
        )


def debug_start_promotion_exam(
    worker_id: str,
    *,
    actor: str = "work_admin",
    forced_mode: Optional[str] = None,
    forced_rapid_variant: Optional[str] = None,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
    rng: Optional[Any] = None,
) -> Dict[str, Any]:
    """Paksa mulai mode ujian promosi tertentu (hanya saat `debug_mode_enabled` aktif).

    Tidak mengubah perilaku acak normal pada `start_promotion_exam`.
    """
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    act = wos._validate_text_identifier(actor, "actor", wos.MAX_ACTOR_LEN)

    if forced_mode is not None:
        if type(forced_mode) is not str or forced_mode not in ALL_EXAM_MODES:
            raise wos.WorkOfficeValidationError(f"forced_mode tidak dikenal: '{forced_mode}'.")
    if forced_rapid_variant is not None:
        if type(forced_rapid_variant) is not str or forced_rapid_variant not in RAPID_SUBVARIANTS:
            raise wos.WorkOfficeValidationError(
                f"forced_rapid_variant tidak dikenal: '{forced_rapid_variant}'."
            )
        if forced_mode is not None and forced_mode != EXAM_MODE_RAPID_VALIDATION:
            raise wos.WorkOfficeValidationError(
                "forced_rapid_variant hanya dapat dipakai dengan forced_mode='rapid_validation'."
            )
        if forced_mode is None:
            forced_mode = EXAM_MODE_RAPID_VALIDATION

    now_dt = wos._now_wib(now)
    generator_rng = _get_rng(rng)

    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        if state["config"].get("debug_mode_enabled") is not True:
            raise wos.WorkOfficeDebugDisabledError("Mode testing/debug sedang nonaktif.")

        report = evaluate_promotion_eligibility_unlocked(state, wid, now_dt=now_dt)
        emp = state["employees"][wid]
        if emp.get("status") != wos.STATUS_PERMANENT:
            raise wos.WorkOfficeStateError(
                f"Hanya karyawan PERMANENT yang dapat dipicu ujian promosi (status: '{emp.get('status')}')."
            )
        if report["manual_admin_only"]:
            raise wos.WorkOfficeStateError(
                "Promosi dari tier ini khusus pengangkatan manual Admin dan tidak menggunakan ujian."
            )
        if emp["promotion_status"] != PROMOTION_STATUS_ELIGIBLE:
            raise wos.WorkOfficeStateError(
                f"Karyawan harus berstatus '{PROMOTION_STATUS_ELIGIBLE}' sebelum memaksa ujian "
                f"(saat ini: '{emp['promotion_status']}')."
            )

        rule = report["rule"]
        required_exams = int(rule["required_exams"])
        is_senior = _is_senior_promotion(rule)
        if forced_mode is not None:
            rest_modes = [m for m in ALL_EXAM_MODES if m != forced_mode]
            extra_count = max(0, required_exams - 1)
            planned_modes = [forced_mode] + generator_rng.sample(rest_modes, extra_count)
        else:
            planned_modes = generator_rng.sample(list(ALL_EXAM_MODES), required_exams)

        first_exam = _create_exam_instance(
            planned_modes[0],
            is_senior=is_senior,
            now_dt=now_dt,
            rng=generator_rng,
            forced_rapid_variant=forced_rapid_variant,
            config=state["config"],
        )
        emp["promotion_exam"] = {
            "target_tier": str(rule["target_tier"]),
            "is_senior_track": is_senior,
            "required_exams": required_exams,
            "planned_modes": planned_modes,
            "current_exam_index": 0,
            "awaiting_next_exam": False,
            "completed_modes": [],
            "overall_passed": None,
            "failure_reason": None,
            "started_at_wib": _format_wib_precise_iso(now_dt),
            "finished_at_wib": None,
            "current_exam": first_exam,
        }
        emp["promotion_status"] = PROMOTION_STATUS_EXAM_IN_PROGRESS
        wos._append_audit(
            state,
            event="DEBUG_PROMOTION_EXAM_FORCED",
            actor=act,
            worker_id=wid,
            now_dt=now_dt,
            details={
                "target_tier": str(rule["target_tier"]),
                "forced_mode": first_exam["mode"],
                "forced_rapid_variant": first_exam.get("subvariant"),
                "required_exams": required_exams,
                "planned_modes": list(planned_modes),
            },
        )
        wos._save_unlocked(path, state)
        return {
            "worker_id": wid,
            "promotion_status": emp["promotion_status"],
            "promotion_exam": sanitize_promotion_exam(emp["promotion_exam"]),
            "resumed": False,
        }


def _require_active_exam_unlocked(
    state: Dict[str, Any],
    worker_id: str,
    expected_mode: str,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    emp = state["employees"].get(worker_id)
    if emp is None:
        raise wos.WorkOfficeStateError(f"Profil karyawan '{worker_id}' tidak ditemukan.")
    wos._ensure_employee_promotion_fields(emp)
    if emp.get("promotion_status") != PROMOTION_STATUS_EXAM_IN_PROGRESS:
        raise wos.WorkOfficeStateError(
            f"Tidak ada ujian promosi aktif (status: '{emp.get('promotion_status')}')."
        )
    exam_state = emp.get("promotion_exam")
    if not isinstance(exam_state, dict):
        raise wos.WorkOfficeStorageError("State promotion_exam tidak valid.")
    current = exam_state.get("current_exam")
    if not isinstance(current, dict) or current.get("mode") != expected_mode:
        raise wos.WorkOfficeStateError(
            f"Ujian aktif bukan mode '{expected_mode}'."
        )
    return emp, exam_state, current


def submit_advanced_quiz(
    worker_id: str,
    answers: Any,
    *,
    nonce: Optional[str] = None,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Nilai jawaban ujian Mode 1 (`advanced_quiz`) dengan validasi timer & nonce server."""
    if type(nonce) is not str or not nonce.strip() or not nonce.isascii():
        raise WorkOfficeAntiCheatError("Nonce sesi ujian tidak valid.")
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    now_dt = wos._now_wib(now)

    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        emp, exam_state, current = _require_active_exam_unlocked(state, wid, EXAM_MODE_ADVANCED_QUIZ)

        started_dt = _parse_wib_iso(str(current["started_at_wib"]))
        deadline_dt = _parse_wib_iso(str(current["deadline_at_wib"]))

        if now_dt < started_dt:
            wos._append_audit(
                state,
                event="PROMOTION_ANTICHEAT_REJECTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={"mode": EXAM_MODE_ADVANCED_QUIZ, "reason": "timestamp_before_start"},
            )
            wos._save_unlocked(path, state)
            raise WorkOfficeAntiCheatError("Timestamp pengiriman ujian tidak valid.")

        if not _verify_nonce(nonce, current.get("nonce")):
            wos._append_audit(
                state,
                event="PROMOTION_ANTICHEAT_REJECTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={"mode": EXAM_MODE_ADVANCED_QUIZ, "reason": "nonce_mismatch"},
            )
            wos._save_unlocked(path, state)
            raise WorkOfficeAntiCheatError("Nonce sesi ujian tidak valid.")

        if now_dt > deadline_dt:
            fail_info = _handle_exam_failed_unlocked(
                state,
                emp,
                "timeout",
                now_dt,
                details={"elapsed_ms": round(_elapsed_ms(started_dt, now_dt), 2)},
            )
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_ADVANCED_QUIZ,
                "passed": False,
                "timed_out": True,
                "correct_count": None,
                "total_questions": len(current.get("questions", [])),
                **fail_info,
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        questions = current.get("questions", [])
        correct_count = wos._normalize_and_grade_answers(questions, answers)
        pass_min = int(current["pass_min"])
        passed = correct_count >= pass_min

        if passed:
            outcome = _handle_exam_passed_unlocked(
                state,
                emp,
                {
                    "exam_id": current.get("exam_id"),
                    "mode": EXAM_MODE_ADVANCED_QUIZ,
                    "subvariant": None,
                    "score": f"{correct_count}/{len(questions)}",
                },
                now_dt,
            )
        else:
            outcome = _handle_exam_failed_unlocked(
                state,
                emp,
                "insufficient_score",
                now_dt,
                details={"correct_count": correct_count, "pass_min": pass_min},
            )

        wos._save_unlocked(path, state)
        return {
            "worker_id": wid,
            "mode": EXAM_MODE_ADVANCED_QUIZ,
            "passed": passed,
            "timed_out": False,
            "correct_count": correct_count,
            "total_questions": len(questions),
            "pass_min": pass_min,
            **outcome,
            "promotion_exam": sanitize_promotion_exam(exam_state),
        }


def submit_vault_defense_turn(
    worker_id: str,
    actions: Any,
    *,
    step_index: int,
    nonce: str,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
) -> Dict[str, Any]:
    """Proses 1 giliran ujian Mode 2 (`vault_defense`) secara deterministik di server."""
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    req_step = wos._validate_strict_int(step_index, "step_index", 0, 10_000)
    now_dt = wos._now_wib(now)

    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        emp, exam_state, current = _require_active_exam_unlocked(state, wid, EXAM_MODE_VAULT_DEFENSE)

        expected_step = int(current.get("step_index") or 0)
        if req_step != expected_step or not _verify_nonce(nonce, current.get("nonce")):
            wos._append_audit(
                state,
                event="PROMOTION_ANTICHEAT_REJECTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={
                    "mode": EXAM_MODE_VAULT_DEFENSE,
                    "reason": "step_or_nonce_mismatch",
                    "expected_step": expected_step,
                    "provided_step": req_step,
                },
            )
            wos._save_unlocked(path, state)
            raise WorkOfficeAntiCheatError("Nonce atau urutan langkah Vault Defense tidak valid.")

        last_dt = _parse_wib_iso(str(current["last_action_at_wib"]))
        deadline_dt = _parse_wib_iso(str(current["deadline_at_wib"]))
        if now_dt < last_dt:
            wos._append_audit(
                state,
                event="PROMOTION_ANTICHEAT_REJECTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={"mode": EXAM_MODE_VAULT_DEFENSE, "reason": "timestamp_regression"},
            )
            wos._save_unlocked(path, state)
            raise WorkOfficeAntiCheatError("Timestamp giliran Vault Defense tidak valid.")

        if now_dt > deadline_dt:
            fail_info = _handle_exam_failed_unlocked(state, emp, "timeout", now_dt)
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_VAULT_DEFENSE,
                "exam_finished": True,
                "timed_out": True,
                "turn_log": ["Waktu ujian Vault Defense habis."],
                **fail_info,
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        validated_actions = _validate_vault_actions(actions, int(current["ap_per_turn"]))
        enemies: List[Dict[str, Any]] = current["active_enemies"]
        defenders: List[Dict[str, Any]] = current["defenders"]
        turn_log: List[str] = []

        # 1. Resolusi aksi pemain
        for act in validated_actions:
            atype = act["type"]
            if atype == "pass":
                turn_log.append("Melewati aksi.")
            elif atype == "strike":
                lane = act["lane"]
                lane_enemies = [e for e in enemies if int(e["lane"]) == lane]
                if not lane_enemies:
                    turn_log.append(f"Strike jalur {lane}: tidak ada target.")
                else:
                    target = min(lane_enemies, key=lambda e: int(e["row"]))
                    target["hp"] = int(target["hp"]) - STRIKE_DAMAGE
                    if target["hp"] <= 0:
                        enemies.remove(target)
                        turn_log.append(f"Strike jalur {lane}: musuh {target['id']} dikalahkan.")
                    else:
                        turn_log.append(
                            f"Strike jalur {lane}: musuh {target['id']} tersisa {target['hp']} HP."
                        )
            elif atype == "deploy":
                lane = act["lane"]
                row = act["row"]
                occupied = any(int(d["lane"]) == lane and int(d["row"]) == row for d in defenders)
                enemy_here = any(int(e["lane"]) == lane and int(e["row"]) == row for e in enemies)
                if occupied or enemy_here:
                    raise wos.WorkOfficeValidationError(
                        f"Sel jalur {lane} baris {row} sedang terisi."
                    )
                unit = act["unit"]
                d_hp = int(DEFENDER_SPECS[unit]["max_hp"])
                defenders.append({
                    "id": f"D-{uuid.uuid4().hex[:4].upper()}",
                    "kind": unit,
                    "lane": lane,
                    "row": row,
                    "hp": d_hp,
                })
                turn_log.append(f"Pasang {unit} di jalur {lane} baris {row}.")
            elif atype == "repair":
                if current.get("repair_used_in_stage"):
                    raise wos.WorkOfficeValidationError("Repair hanya dapat dipakai 1x per stage.")
                current["repair_used_in_stage"] = True
                before_hp = int(current["vault_hp"])
                current["vault_hp"] = min(int(current["max_vault_hp"]), before_hp + REPAIR_AMOUNT)
                turn_log.append(
                    f"Repair brankas: HP {before_hp} -> {current['vault_hp']}."
                )

        # 2. Tembakan otomatis unit pertahanan (Sentinel, Aegis, Railgun piercing)
        for d in defenders:
            d_kind = d["kind"]
            d_lane = int(d["lane"])
            d_row = int(d["row"])
            if d_kind == DEFENDER_SENTINEL:
                targets = [e for e in enemies if int(e["lane"]) == d_lane and int(e["row"]) >= d_row]
                if targets:
                    target = min(targets, key=lambda e: int(e["row"]))
                    target["hp"] = int(target["hp"]) - SENTINEL_DAMAGE
                    if target["hp"] <= 0:
                        enemies.remove(target)
                        turn_log.append(f"Sentinel jalur {d_lane} mengalahkan {target['id']}.")
                    else:
                        turn_log.append(f"Sentinel jalur {d_lane} menembak {target['id']} (HP {target['hp']}).")
            elif d_kind == DEFENDER_AEGIS:
                targets = [e for e in enemies if int(e["lane"]) == d_lane and int(e["row"]) >= d_row]
                if targets:
                    target = min(targets, key=lambda e: int(e["row"]))
                    target["hp"] = int(target["hp"]) - AEGIS_DAMAGE
                    if target["hp"] <= 0:
                        enemies.remove(target)
                        turn_log.append(f"Aegis jalur {d_lane} mengalahkan {target['id']}.")
                    else:
                        turn_log.append(f"Aegis jalur {d_lane} menembak {target['id']} (HP {target['hp']}).")
            elif d_kind == DEFENDER_RAILGUN:
                targets = sorted(
                    (e for e in enemies if int(e["lane"]) == d_lane and int(e["row"]) >= d_row),
                    key=lambda e: int(e["row"]),
                )
                if targets:
                    parts: List[str] = []
                    for target in targets:
                        target["hp"] = int(target["hp"]) - RAILGUN_DAMAGE
                        if target["hp"] <= 0:
                            enemies.remove(target)
                            parts.append(f"{target['id']} tumbang")
                        else:
                            parts.append(f"{target['id']} HP {target['hp']}")
                    turn_log.append(
                        f"Railgun jalur {d_lane} menembus {len(targets)} musuh ({', '.join(parts)})."
                    )

        # 3. Gerakan & serangan musuh
        surviving_enemies: List[Dict[str, Any]] = []
        for e in sorted(enemies, key=lambda item: (int(item["row"]), int(item["lane"]))):
            e_lane = int(e["lane"])
            e_row = int(e["row"])
            e_dmg = int(e["dmg"])
            if e_row == 0:
                current["vault_hp"] = max(0, int(current["vault_hp"]) - e_dmg)
                turn_log.append(f"Musuh {e['id']} menyerang brankas (-{e_dmg} HP).")
                continue
            next_row = e_row - 1
            blocker = next(
                (d for d in defenders if int(d["lane"]) == e_lane and int(d["row"]) == next_row),
                None,
            )
            if blocker is not None:
                blocker["hp"] = int(blocker["hp"]) - e_dmg
                if blocker["hp"] <= 0:
                    defenders.remove(blocker)
                    turn_log.append(f"{blocker['kind']} di jalur {e_lane} baris {next_row} hancur.")
                else:
                    turn_log.append(
                        f"{blocker['kind']} menahan {e['id']} (HP tersisa {blocker['hp']})."
                    )
                surviving_enemies.append(e)
            else:
                e["row"] = next_row
                surviving_enemies.append(e)
        current["active_enemies"] = surviving_enemies

        # 4. Cek kekalahan
        if int(current["vault_hp"]) <= 0:
            fail_info = _handle_exam_failed_unlocked(
                state,
                emp,
                "vault_destroyed",
                now_dt,
                details={"stage": current["stage"], "turn": current["turn"]},
            )
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_VAULT_DEFENSE,
                "exam_finished": True,
                "timed_out": False,
                "turn_log": turn_log,
                **fail_info,
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        # 5. Spawn gelombang berikutnya atau cek penyelesaian stage
        stage_key = str(int(current["stage"]))
        remaining_waves = current["wave_schedule"].get(stage_key, [])
        if remaining_waves:
            spawned = _spawn_next_wave_unlocked(current)
            turn_log.append(f"Gelombang baru muncul ({spawned} musuh).")

        stage_cleared = (not current["active_enemies"]) and (
            not current["wave_schedule"].get(stage_key, [])
        )
        if stage_cleared:
            cur_stage = int(current["stage"])
            total_stages = int(current["total_stages"])
            if cur_stage >= total_stages:
                pass_info = _handle_exam_passed_unlocked(
                    state,
                    emp,
                    {
                        "exam_id": current.get("exam_id"),
                        "mode": EXAM_MODE_VAULT_DEFENSE,
                        "subvariant": None,
                        "score": f"HP {current['vault_hp']}/{current['max_vault_hp']}",
                    },
                    now_dt,
                )
                wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "mode": EXAM_MODE_VAULT_DEFENSE,
                    "exam_finished": True,
                    "timed_out": False,
                    "turn_log": turn_log,
                    **pass_info,
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                }
            current["stage"] = cur_stage + 1
            current["turn"] = 1
            current["defenders"] = []
            current["repair_used_in_stage"] = False
            _spawn_next_wave_unlocked(current)
            turn_log.append(f"Stage {cur_stage} selesai! Memasuki Stage {current['stage']}.")
        else:
            current["turn"] = int(current["turn"]) + 1
            if current["turn"] > int(current["max_turns_per_stage"]):
                fail_info = _handle_exam_failed_unlocked(
                    state,
                    emp,
                    "max_turns_exceeded",
                    now_dt,
                    details={"stage": current["stage"]},
                )
                wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "mode": EXAM_MODE_VAULT_DEFENSE,
                    "exam_finished": True,
                    "timed_out": False,
                    "turn_log": turn_log,
                    **fail_info,
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                }

        current["step_index"] = expected_step + 1
        current["nonce"] = _new_nonce()
        current["last_action_at_wib"] = _format_wib_precise_iso(now_dt)
        current["last_turn_log"] = list(turn_log)
        wos._save_unlocked(path, state)
        return {
            "worker_id": wid,
            "mode": EXAM_MODE_VAULT_DEFENSE,
            "exam_finished": False,
            "timed_out": False,
            "turn_log": turn_log,
            "promotion_status": emp["promotion_status"],
            "promotion_exam": sanitize_promotion_exam(exam_state),
        }


def submit_rapid_validation_action(
    worker_id: str,
    *,
    step_index: int,
    nonce: str,
    row: Optional[int] = None,
    col: Optional[int] = None,
    cell_index: Optional[int] = None,
    now: Optional[datetime] = None,
    data_folder: Optional[os.PathLike | str] = None,
    rng: Optional[Any] = None,
) -> Dict[str, Any]:
    """Proses 1 klik ujian Mode 3 (`rapid_validation`) dengan validasi anti-cheat ketat."""
    wid = wos._validate_text_identifier(worker_id, "worker_id", wos.MAX_WORKER_ID_LEN)
    req_step = wos._validate_strict_int(step_index, "step_index", 0, 10_000)
    now_dt = wos._now_wib(now)
    generator_rng = _get_rng(rng)

    path = wos._resolve_office_path(data_folder)
    lock_path = wos._resolve_lock_path(data_folder)
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(path)
        emp, exam_state, current = _require_active_exam_unlocked(state, wid, EXAM_MODE_RAPID_VALIDATION)

        expected_step = int(current.get("step_index") or 0)
        if req_step != expected_step or not _verify_nonce(nonce, current.get("nonce")):
            wos._append_audit(
                state,
                event="PROMOTION_ANTICHEAT_REJECTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={
                    "mode": EXAM_MODE_RAPID_VALIDATION,
                    "subvariant": current.get("subvariant"),
                    "reason": "step_or_nonce_mismatch",
                    "expected_step": expected_step,
                    "provided_step": req_step,
                },
            )
            wos._save_unlocked(path, state)
            raise WorkOfficeAntiCheatError("Nonce atau step_index Rapid Validation tidak valid.")

        started_dt = _parse_wib_iso(str(current["started_at_wib"]))
        last_dt = _parse_wib_iso(str(current["last_action_at_wib"]))
        deadline_dt = _parse_wib_iso(str(current["deadline_at_wib"]))

        if now_dt < last_dt:
            wos._append_audit(
                state,
                event="PROMOTION_ANTICHEAT_REJECTED",
                actor=wid,
                worker_id=wid,
                now_dt=now_dt,
                details={
                    "mode": EXAM_MODE_RAPID_VALIDATION,
                    "subvariant": current.get("subvariant"),
                    "reason": "timestamp_regression",
                },
            )
            wos._save_unlocked(path, state)
            raise WorkOfficeAntiCheatError("Timestamp klik Rapid Validation tidak valid.")

        if now_dt > deadline_dt:
            fail_info = _handle_exam_failed_unlocked(
                state,
                emp,
                "timeout",
                now_dt,
                details={"subvariant": current.get("subvariant")},
            )
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_RAPID_VALIDATION,
                "subvariant": current.get("subvariant"),
                "hit": False,
                "exam_finished": True,
                "timed_out": True,
                **fail_info,
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        interval_ms = _elapsed_ms(last_dt, now_dt)
        current.setdefault("click_intervals_ms", []).append(round(interval_ms, 2))
        if interval_ms < RAPID_MIN_CLICK_INTERVAL_MS:
            current["fast_click_count"] = int(current.get("fast_click_count") or 0) + 1
            if current["fast_click_count"] >= RAPID_MAX_FAST_CLICKS:
                wos._append_audit(
                    state,
                    event="PROMOTION_ANTICHEAT_REJECTED",
                    actor=wid,
                    worker_id=wid,
                    now_dt=now_dt,
                    details={
                        "mode": EXAM_MODE_RAPID_VALIDATION,
                        "subvariant": current.get("subvariant"),
                        "reason": "anticheat_inhuman_speed",
                        "interval_ms": round(interval_ms, 2),
                        "fast_click_count": current["fast_click_count"],
                    },
                )
                _handle_exam_failed_unlocked(
                    state,
                    emp,
                    "anticheat_inhuman_speed",
                    now_dt,
                    details={"interval_ms": round(interval_ms, 2)},
                )
                wos._save_unlocked(path, state)
                raise WorkOfficeAntiCheatError(
                    "Aktivitas klik terdeteksi terlalu cepat (< 80 ms berulang). Ujian dibatalkan."
                )

        subvariant = current["subvariant"]
        total_steps = int(current["total_steps"])

        if subvariant == RAPID_SUBVARIANT_MOVING_TARGET:
            grid_size = int(current["grid_size"])
            if row is None or col is None:
                raise wos.WorkOfficeValidationError("Parameter row dan col wajib diisi untuk moving_target.")
            r_val = wos._validate_strict_int(row, "row", 0, grid_size - 1)
            c_val = wos._validate_strict_int(col, "col", 0, grid_size - 1)
            target = tuple(current["server_target"])
            anomalies = {tuple(a) for a in current["server_anomalies"]}

            if (r_val, c_val) in anomalies:
                fail_info = _handle_exam_failed_unlocked(
                    state,
                    emp,
                    "anomaly_clicked",
                    now_dt,
                    details={"row": r_val, "col": c_val, "step_index": expected_step},
                )
                wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "mode": EXAM_MODE_RAPID_VALIDATION,
                    "subvariant": subvariant,
                    "hit": False,
                    "exam_finished": True,
                    "timed_out": False,
                    **fail_info,
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                }

            if (r_val, c_val) == target:
                next_step = expected_step + 1
                if next_step >= total_steps:
                    total_elapsed_ms = _elapsed_ms(started_dt, now_dt)
                    if total_elapsed_ms < total_steps * RAPID_MIN_CLICK_INTERVAL_MS:
                        wos._append_audit(
                            state,
                            event="PROMOTION_ANTICHEAT_REJECTED",
                            actor=wid,
                            worker_id=wid,
                            now_dt=now_dt,
                            details={
                                "mode": EXAM_MODE_RAPID_VALIDATION,
                                "subvariant": subvariant,
                                "reason": "anticheat_inhuman_total_time",
                                "total_elapsed_ms": round(total_elapsed_ms, 2),
                            },
                        )
                        _handle_exam_failed_unlocked(state, emp, "anticheat_inhuman_speed", now_dt)
                        wos._save_unlocked(path, state)
                        raise WorkOfficeAntiCheatError(
                            "Total waktu penyelesaian di bawah ambang fisik wajar. Ujian dibatalkan."
                        )
                    pass_info = _handle_exam_passed_unlocked(
                        state,
                        emp,
                        {
                            "exam_id": current.get("exam_id"),
                            "mode": EXAM_MODE_RAPID_VALIDATION,
                            "subvariant": subvariant,
                            "score": f"{total_steps}/{total_steps}",
                        },
                        now_dt,
                    )
                    wos._save_unlocked(path, state)
                    return {
                        "worker_id": wid,
                        "mode": EXAM_MODE_RAPID_VALIDATION,
                        "subvariant": subvariant,
                        "hit": True,
                        "exam_finished": True,
                        "timed_out": False,
                        **pass_info,
                        "promotion_exam": sanitize_promotion_exam(exam_state),
                    }

                new_cells, new_target, new_anomalies = _build_moving_target_cells(
                    grid_size, generator_rng, exclude_pos=target
                )
                current["cells"] = new_cells
                current["server_target"] = list(new_target)
                current["server_anomalies"] = [list(a) for a in new_anomalies]
                current["step_index"] = next_step
                current["nonce"] = _new_nonce()
                current["last_action_at_wib"] = _format_wib_precise_iso(now_dt)
                wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "mode": EXAM_MODE_RAPID_VALIDATION,
                    "subvariant": subvariant,
                    "hit": True,
                    "exam_finished": False,
                    "timed_out": False,
                    "promotion_status": emp["promotion_status"],
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                }

            # Klik sel kosong -> hitung miss
            current["misses"] = int(current.get("misses") or 0) + 1
            if current["misses"] > int(current.get("max_misses") or MOVING_TARGET_MAX_MISSES):
                fail_info = _handle_exam_failed_unlocked(
                    state,
                    emp,
                    "too_many_misses",
                    now_dt,
                    details={"misses": current["misses"]},
                )
                wos._save_unlocked(path, state)
                return {
                    "worker_id": wid,
                    "mode": EXAM_MODE_RAPID_VALIDATION,
                    "subvariant": subvariant,
                    "hit": False,
                    "exam_finished": True,
                    "timed_out": False,
                    **fail_info,
                    "promotion_exam": sanitize_promotion_exam(exam_state),
                }
            current["nonce"] = _new_nonce()
            current["last_action_at_wib"] = _format_wib_precise_iso(now_dt)
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_RAPID_VALIDATION,
                "subvariant": subvariant,
                "hit": False,
                "exam_finished": False,
                "timed_out": False,
                "misses": current["misses"],
                "promotion_status": emp["promotion_status"],
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        # subvariant == RAPID_SUBVARIANT_NUMBER_SEQUENCE
        numbers = current["numbers"]
        if cell_index is None:
            raise wos.WorkOfficeValidationError("Parameter cell_index wajib diisi untuk number_sequence.")
        idx_val = wos._validate_strict_int(cell_index, "cell_index", 0, len(numbers) - 1)
        expected_num = int(current["server_expected_number"])
        clicked_num = int(numbers[idx_val])

        if clicked_num != expected_num:
            fail_info = _handle_exam_failed_unlocked(
                state,
                emp,
                "wrong_sequence",
                now_dt,
                details={"expected_number": expected_num, "clicked_number": clicked_num},
            )
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_RAPID_VALIDATION,
                "subvariant": subvariant,
                "hit": False,
                "exam_finished": True,
                "timed_out": False,
                **fail_info,
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        next_step = expected_step + 1
        if next_step >= total_steps:
            total_elapsed_ms = _elapsed_ms(started_dt, now_dt)
            if total_elapsed_ms < total_steps * RAPID_MIN_CLICK_INTERVAL_MS:
                wos._append_audit(
                    state,
                    event="PROMOTION_ANTICHEAT_REJECTED",
                    actor=wid,
                    worker_id=wid,
                    now_dt=now_dt,
                    details={
                        "mode": EXAM_MODE_RAPID_VALIDATION,
                        "subvariant": subvariant,
                        "reason": "anticheat_inhuman_total_time",
                        "total_elapsed_ms": round(total_elapsed_ms, 2),
                    },
                )
                _handle_exam_failed_unlocked(state, emp, "anticheat_inhuman_speed", now_dt)
                wos._save_unlocked(path, state)
                raise WorkOfficeAntiCheatError(
                    "Total waktu penyelesaian di bawah ambang fisik wajar. Ujian dibatalkan."
                )
            pass_info = _handle_exam_passed_unlocked(
                state,
                emp,
                {
                    "exam_id": current.get("exam_id"),
                    "mode": EXAM_MODE_RAPID_VALIDATION,
                    "subvariant": subvariant,
                    "score": f"{total_steps}/{total_steps}",
                },
                now_dt,
            )
            wos._save_unlocked(path, state)
            return {
                "worker_id": wid,
                "mode": EXAM_MODE_RAPID_VALIDATION,
                "subvariant": subvariant,
                "hit": True,
                "exam_finished": True,
                "timed_out": False,
                **pass_info,
                "promotion_exam": sanitize_promotion_exam(exam_state),
            }

        next_num = expected_num + 1
        current["server_expected_number"] = next_num
        current["server_expected_cell_index"] = numbers.index(next_num)
        current["step_index"] = next_step
        current["nonce"] = _new_nonce()
        current["last_action_at_wib"] = _format_wib_precise_iso(now_dt)
        wos._save_unlocked(path, state)
        return {
            "worker_id": wid,
            "mode": EXAM_MODE_RAPID_VALIDATION,
            "subvariant": subvariant,
            "hit": True,
            "exam_finished": False,
            "timed_out": False,
            "promotion_status": emp["promotion_status"],
            "promotion_exam": sanitize_promotion_exam(exam_state),
        }
