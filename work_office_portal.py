"""work_office_portal.py: Antarmuka Tahap 3 /work/office (User & Panel HRD/Admin).

- Seluruh rute berada di bawah prefix `/work/office` agar otomatis ikut
  `_GlobalFreezeMiddleware` (Work Freeze + Global Freeze) tanpa mengubah middleware di `main.py`.
- Memakai sesi `/work` yang sudah ada (cookie `celeste_work_session` yang disinkronkan
  dari `work_portal.py`, atau header `X-Work-Session` untuk klien API/tes).
- Tanpa impor `gradio` di level modul agar cold-import `main.py` tetap ringan.
- Tidak pernah mengirim kunci jawaban (`correct_answer`) ke respons HTML maupun JSON.
- Panel HRD/Admin mewajibkan sesi `work_admin` (`WADM-...`); user biasa ditolak HTTP 403 fail-closed.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from file_lock import get_process_file_lock
from numeric_input import parse_whole_number
import work_office_payroll as wop
import work_office_promotion as wopromo
import work_office_service as wos
import work_service


_logger = logging.getLogger(__name__)

OFFICE_SESSION_COOKIE = "celeste_work_session"
OFFICE_SESSION_HEADER = "X-Work-Session"
OFFICE_CSRF_HEADER = "X-Office-CSRF"
_NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_HTML_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}

router = APIRouter(prefix="/work/office", include_in_schema=False)


# ═══════════════════════════════════════════════════════════════
# UTILITAS KEAMANAN, SESI, CSRF, & SANITASI
# ═══════════════════════════════════════════════════════════════

_FORBIDDEN_SECRET_KEYS = frozenset({
    "correct_answer",
    "wave_schedule",
    "server_target",
    "server_anomalies",
    "server_expected_number",
    "server_expected_cell_index",
    "fast_click_count",
    "click_intervals_ms",
})


def _strip_secret_keys(obj: Any) -> Any:
    """Buang kunci jawaban & state rahasia server secara rekursif sebelum serialisasi."""
    if isinstance(obj, Mapping):
        return {
            str(k): _strip_secret_keys(v)
            for k, v in obj.items()
            if str(k) not in _FORBIDDEN_SECRET_KEYS
        }
    if isinstance(obj, list):
        return [_strip_secret_keys(item) for item in obj]
    if isinstance(obj, tuple):
        return [_strip_secret_keys(item) for item in obj]
    return obj


def _parse_optional_strict_int(raw: Any, field_name: str) -> Optional[int]:
    if raw in (None, ""):
        return None
    if isinstance(raw, (bool, float)):
        raise ValueError(f"{field_name} harus berupa bilangan bulat murni.")
    return parse_whole_number(raw)


def _json_response(payload: Mapping[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        content=_strip_secret_keys(dict(payload)),
        status_code=status_code,
        headers=_NO_STORE_HEADERS,
    )


def compute_office_csrf_token(session_token: str) -> str:
    """Hitung token CSRF terikat sesi menggunakan secret persisten `/work`."""
    secret = work_service.get_work_browser_state_secret().encode("utf-8")
    msg = f"work-office-csrf:{session_token}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def _extract_session_token(request: Request) -> str:
    header_tok = (request.headers.get(OFFICE_SESSION_HEADER) or "").strip()
    if header_tok:
        return header_tok
    cookie_tok = (request.cookies.get(OFFICE_SESSION_COOKIE) or "").strip()
    return cookie_tok


def _resolve_session(request: Request) -> Tuple[Optional[str], Optional[dict], str, str]:
    """Validasi sesi `/work` fail-closed.

    Return: `(role, ctx, error_msg, session_token)`.
    """
    token = _extract_session_token(request)
    if not token:
        return None, None, "Sesi /work tidak ditemukan. Silakan masuk melalui /work/.", ""
    try:
        role, ctx, err = work_service.resolve_work_session(token)
    except Exception:
        _logger.exception("Gagal memvalidasi sesi /work untuk /work/office")
        return None, None, "Layanan sesi sementara tidak tersedia.", ""
    if role not in ("worker", "work_admin") or not isinstance(ctx, dict):
        return None, None, err or "Sesi /work tidak valid atau telah berakhir.", ""
    return role, ctx, "", token


def _verify_origin(request: Request) -> Optional[JSONResponse]:
    origins = request.headers.getlist("origin")
    if not origins:
        if (
            request.method == "POST"
            and not request.headers.get(OFFICE_SESSION_HEADER, "").strip()
            and request.cookies.get(OFFICE_SESSION_COOKIE, "").strip()
        ):
            return _json_response({"ok": False, "error": "Origin permintaan ditolak."}, 403)
        return None
    if len(origins) != 1:
        return _json_response({"ok": False, "error": "Origin permintaan ditolak."}, 403)
    origin = origins[0].strip()
    try:
        parsed = urlparse(origin)
    except ValueError:
        return _json_response({"ok": False, "error": "Origin permintaan ditolak."}, 403)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.path not in ("", "/")
        or parsed.params or parsed.query or parsed.fragment
        or parsed.username is not None or parsed.password is not None
        or any(char in origin for char in ";?#\t\r\n")
    ):
        return _json_response({"ok": False, "error": "Origin permintaan ditolak."}, 403)
    req_host = (request.headers.get("host") or "").strip().lower()
    if not req_host or parsed.netloc.lower() != req_host:
        return _json_response({"ok": False, "error": "Origin permintaan tidak cocok."}, 403)
    return None


def _verify_origin_and_csrf(
    request: Request,
    session_token: str,
    body_csrf: str = "",
) -> Optional[JSONResponse]:
    origin_err = _verify_origin(request)
    if origin_err is not None:
        return origin_err
    provided = (request.headers.get(OFFICE_CSRF_HEADER) or "").strip() or (body_csrf or "").strip()
    try:
        expected = compute_office_csrf_token(session_token)
    except Exception:
        _logger.exception("Gagal membuat CSRF token /work/office")
        return _json_response({"ok": False, "error": "Validasi keamanan gagal."}, 500)
    if not provided or not hmac.compare_digest(provided, expected):
        return _json_response({"ok": False, "error": "Token CSRF tidak valid."}, 403)
    return None


async def _parse_json_body(request: Request) -> Tuple[Optional[dict], Optional[JSONResponse]]:
    try:
        raw = await request.body()
        if not raw:
            return {}, None
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, _json_response({"ok": False, "error": "Payload JSON tidak valid."}, 400)
    if not isinstance(data, dict):
        return None, _json_response({"ok": False, "error": "Payload JSON harus berupa objek."}, 400)
    return data, None


def _require_auth_api(request: Request) -> Tuple[Optional[str], Optional[dict], str, Optional[JSONResponse]]:
    role, ctx, err, token = _resolve_session(request)
    if role is None or ctx is None:
        return None, None, "", _json_response(
            {"ok": False, "error": err or "Sesi /work tidak valid atau belum login."},
            status_code=401,
        )
    return role, ctx, token, None


def _require_admin_api(request: Request) -> Tuple[Optional[dict], str, Optional[JSONResponse]]:
    role, ctx, token, err_resp = _require_auth_api(request)
    if err_resp is not None:
        return None, "", err_resp
    if role != "work_admin" or ctx is None:
        return None, "", _json_response(
            {"ok": False, "error": "Akses khusus HRD / Admin Work Hub."},
            status_code=403,
        )
    return ctx, token, None


def _require_worker_api(request: Request) -> Tuple[Optional[str], str, Optional[JSONResponse]]:
    role, ctx, token, err_resp = _require_auth_api(request)
    if err_resp is not None:
        return None, "", err_resp
    if role != "worker" or ctx is None:
        return None, "", _json_response(
            {"ok": False, "error": "Endpoint ini khusus untuk akun pekerja /work."},
            status_code=403,
        )
    worker_id = str(ctx.get("bank_username") or "").strip().lower()
    if not worker_id:
        return None, "", _json_response(
            {"ok": False, "error": "Identitas pekerja tidak valid."},
            status_code=401,
        )
    return worker_id, token, None


# ═══════════════════════════════════════════════════════════════
# PEMBENTUK STATE TER-SANITASI
# ═══════════════════════════════════════════════════════════════

def _list_sanitized_shifts(worker_id: Optional[str] = None) -> List[Dict[str, Any]]:
    lock_path = wos._resolve_lock_path()
    office_path = wos._resolve_office_path()
    with get_process_file_lock(lock_path):
        state = wos._load_or_init_unlocked(office_path)
        items: List[Dict[str, Any]] = []
        for sh in state["shifts"].values():
            if not isinstance(sh, Mapping):
                continue
            if worker_id is not None and sh.get("worker_id") != worker_id:
                continue
            items.append(wos._sanitize_shift(sh))
    items.sort(key=lambda s: str(s.get("started_at_wib") or ""), reverse=True)
    return items


def _fmt_rp(amount: Optional[int]) -> str:
    n = int(amount or 0)
    sign = "-" if n < 0 else ""
    return f"{sign}Rp\u00a0{abs(n):,}".replace(",", ".")


def _build_user_state(worker_id: str) -> Dict[str, Any]:
    now_dt = wos._now_wib()
    today_wib = wos._format_wib_date(now_dt)
    cfg = wos.get_office_config()
    quota = wos.get_quota_status()
    emp = wos.get_employee_profile(worker_id)
    promotion = None
    if emp is not None:
        promotion = wopromo.get_promotion_status(worker_id, now=now_dt)
        emp = wos.get_employee_profile(worker_id)
    shifts = _list_sanitized_shifts(worker_id=worker_id)
    freeze_open, freeze_message = work_office_freeze_status()
    cash_status = wop.get_company_cash_status(now=now_dt)

    active_shift = next(
        (
            sh for sh in shifts
            if sh.get("shift_date_wib") == today_wib
            and sh.get("debug_reset_released") is not True
            and sh.get("status") == wos.SHIFT_STATUS_IN_PROGRESS
        ),
        None,
    )
    today_shift_completed = any(
        sh.get("shift_date_wib") == today_wib
        and sh.get("debug_reset_released") is not True
        and sh.get("status") == wos.SHIFT_STATUS_COMPLETED
        for sh in shifts
    )

    can_start = False
    reason = ""
    required_cash_rp = 0
    company_cash_rp = int(cash_status.get("company_cash_rp", 0))

    if emp and emp.get("status") in wos.ACTIVE_EMPLOYMENT_STATUSES:
        required_cash_rp = wos.compute_max_possible_shift_gross_rp(
            int(emp.get("daily_salary_rp") or 0),
            int(cfg.get("max_accuracy_bonus_pct", 0)),
        )
        if not freeze_open:
            reason = freeze_message or "Layanan sedang dibekukan sementara."
        elif today_shift_completed:
            reason = f"Shift hari ini ({today_wib} WIB) sudah selesai. Silakan kembali besok."
        elif active_shift is not None:
            can_start = True
            reason = "Shift hari ini sedang berlangsung."
        elif company_cash_rp < required_cash_rp:
            reason = (
                f"Kas perusahaan belum mencukupi untuk memulai shift "
                f"(butuh {_fmt_rp(required_cash_rp)}, tersedia {_fmt_rp(company_cash_rp)})."
            )
        else:
            can_start = True
            reason = "Siap memulai shift harian."

    open_tiers = []
    for tid in cfg.get("open_application_tiers", []):
        tcfg = cfg.get("tiers", {}).get(tid)
        if not isinstance(tcfg, Mapping):
            continue
        group = str(tcfg.get("role_group") or wos.ROLE_GROUP_REGULAR)
        q_bucket = quota.get(group, {"used": 0, "max": 0, "remaining": 0})
        open_tiers.append({
            "tier_id": tid,
            "label": str(tcfg.get("label") or tid),
            "role_group": group,
            "daily_salary_rp": int(tcfg.get("daily_salary_rp", 0)),
            "min_salary_rp": int(tcfg.get("min_salary_rp", 0)),
            "max_salary_rp": int(tcfg.get("max_salary_rp", 0)),
            "quota_used": int(q_bucket.get("used", 0)),
            "quota_max": int(q_bucket.get("max", 0)),
            "quota_remaining": int(q_bucket.get("remaining", 0)),
        })

    cooldown_active = False
    if emp and emp.get("status") == wos.STATUS_TEST_FAILED:
        cd = str(emp.get("cooldown_until_wib") or "")
        cooldown_active = bool(cd and today_wib < cd)

    return _strip_secret_keys({
        "mode": "worker",
        "worker_id": worker_id,
        "today_wib": today_wib,
        "config": {
            "pay_period_mode": cfg.get("pay_period_mode"),
            "payroll_tax_pct": cfg.get("payroll_tax_pct"),
            "probation_shifts_required": cfg.get("probation_shifts_required"),
            "max_accuracy_bonus_pct": cfg.get("max_accuracy_bonus_pct"),
            "open_application_tiers": cfg.get("open_application_tiers"),
            "hrd_slot_locked": bool(cfg.get("hrd_slot_locked", True)),
            "promotion_cooldown_days": int(cfg.get("promotion_cooldown_days", 2)),
            "promotion_rules": cfg.get("promotion_rules"),
            "tiers": cfg.get("tiers"),
        },
        "quota": quota,
        "open_tiers": open_tiers,
        "employee": emp,
        "promotion": promotion,
        "cooldown_active": cooldown_active,
        "shifts": shifts,
        "active_shift": active_shift,
        "today_shift_completed": today_shift_completed,
        "freeze_open": freeze_open,
        "freeze_message": freeze_message,
        "cash_status": cash_status,
        "shift_eligibility": {
            "can_start": can_start,
            "reason": reason,
            "required_cash_rp": required_cash_rp,
            "company_cash_rp": company_cash_rp,
        },
    })


def _build_admin_state(actor: str) -> Dict[str, Any]:
    now_dt = wos._now_wib()
    today_wib = wos._format_wib_date(now_dt)
    cfg = wos.get_office_config()
    quota = wos.get_quota_status()
    cash_status = wop.get_company_cash_status(now=now_dt)
    pending = wos.list_employees(status=wos.STATUS_PENDING_HRD)
    employees = wos.list_employees()
    pending_promotions = [
        e for e in employees
        if e.get("status") == wos.STATUS_PERMANENT
        and e.get("promotion_status") == wos.PROMOTION_STATUS_PENDING_HRD_APPROVAL
    ]
    shifts = _list_sanitized_shifts()
    freeze_open, freeze_message = work_office_freeze_status()

    today_shifts_by_worker: Dict[str, List[Mapping[str, Any]]] = {}
    for sh in shifts:
        if sh.get("shift_date_wib") != today_wib or sh.get("debug_reset_released") is True:
            continue
        swid = str(sh.get("worker_id") or "")
        if swid:
            today_shifts_by_worker.setdefault(swid, []).append(sh)

    worker_summaries: Dict[str, Dict[str, Any]] = {}
    for emp in employees:
        wid = str(emp.get("worker_id") or "")
        w_today = today_shifts_by_worker.get(wid, [])
        in_prog = next((sh for sh in w_today if sh.get("status") == wos.SHIFT_STATUS_IN_PROGRESS), None)
        comp = next((sh for sh in w_today if sh.get("status") == wos.SHIFT_STATUS_COMPLETED), None)
        if in_prog is not None:
            has_shift_today = True
            today_status = wos.SHIFT_STATUS_IN_PROGRESS
            today_payout = None
        elif comp is not None:
            has_shift_today = True
            today_status = wos.SHIFT_STATUS_COMPLETED
            pe = comp.get("payroll_estimate")
            today_payout = pe.get("payout_status") if isinstance(pe, Mapping) else None
        else:
            has_shift_today = False
            today_status = "NONE"
            today_payout = None

        emp["has_shift_today_wib"] = has_shift_today
        emp["today_shift_status"] = today_status
        emp["today_shift_payout_status"] = today_payout
        worker_summaries[wid] = {
            "status": emp.get("status"),
            "tier": emp.get("tier_id") or emp.get("applied_tier_id"),
            "completed_shifts": int(emp.get("total_shifts_completed", 0)),
            "promotion_status": emp.get("promotion_status") or wos.PROMOTION_STATUS_NONE,
            "has_shift_today_wib": has_shift_today,
            "today_shift_status": today_status,
            "today_shift_payout_status": today_payout,
        }

    return _strip_secret_keys({
        "mode": "admin",
        "actor": actor,
        "today_wib": today_wib,
        "config": cfg,
        "quota": quota,
        "cash_status": cash_status,
        "pending_applicants": pending,
        "pending_promotions": pending_promotions,
        "employees": employees,
        "worker_summaries": worker_summaries,
        "shifts": shifts,
        "freeze_open": freeze_open,
        "freeze_message": freeze_message,
        "debug_mode_enabled": bool(cfg.get("debug_mode_enabled", False)),
    })


def work_office_freeze_status() -> Tuple[bool, str]:
    return wop.check_payroll_freeze_gates()


# ═══════════════════════════════════════════════════════════════
# TEMPLATE HTML DARK-MODE RESPONSIF
# ═══════════════════════════════════════════════════════════════

_OFFICE_CSS = """
:root {
  color-scheme: dark;
  --bg: #0b1120;
  --panel: #111a2e;
  --panel-soft: #17223a;
  --border: rgba(148, 163, 184, 0.22);
  --text: #e2e8f0;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --accent-strong: #0284c7;
  --ok: #34d399;
  --warn: #fbbf24;
  --bad: #f87171;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  background: radial-gradient(circle at top right, #16233d 0%, var(--bg) 52%);
  color: var(--text);
  min-height: 100vh;
}
.wrap { max-width: 1120px; margin: 0 auto; padding: 20px 16px 48px; }
.topbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 12px; padding: 14px 18px; border: 1px solid var(--border);
  border-radius: 14px; background: rgba(17, 26, 46, 0.9); margin-bottom: 18px;
}
.brand { font-size: 1.15rem; font-weight: 800; letter-spacing: 0.03em; color: #f8fafc; }
.brand-sub { font-size: 0.8rem; color: var(--muted); margin-top: 2px; }
.nav { display: flex; flex-wrap: wrap; gap: 8px; }
.btn, a.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 6px;
  padding: 8px 14px; border-radius: 9px; font-size: 0.84rem; font-weight: 600;
  border: 1px solid var(--border); background: var(--panel-soft); color: var(--text);
  text-decoration: none; cursor: pointer; transition: 0.15s ease;
}
.btn:hover:not(:disabled) { border-color: var(--accent); color: #f8fafc; }
.btn:disabled { opacity: 0.45; cursor: not-allowed; }
.btn-primary { background: linear-gradient(135deg, #0ea5e9, #0369a1); border-color: #38bdf8; color: #fff; }
.btn-ok { background: rgba(16, 185, 129, 0.18); border-color: rgba(52, 211, 153, 0.5); color: #a7f3d0; }
.btn-danger { background: rgba(239, 68, 68, 0.18); border-color: rgba(248, 113, 113, 0.5); color: #fecaca; }
.card {
  background: var(--panel); border: 1px solid var(--border);
  border-radius: 14px; padding: 18px; margin-bottom: 16px;
}
.card h2 { margin: 0 0 10px; font-size: 1.05rem; color: #f8fafc; }
.card h3 { margin: 14px 0 8px; font-size: 0.94rem; color: #cbd5e1; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
.kpi {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 12px; padding: 12px 14px;
}
.kpi-lbl { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
.kpi-val { font-size: 1.15rem; font-weight: 800; margin-top: 4px; white-space: nowrap; font-variant-numeric: tabular-nums; }
.badge {
  display: inline-flex; align-items: center; padding: 3px 9px; border-radius: 999px;
  font-size: 0.72rem; font-weight: 700; border: 1px solid var(--border); background: var(--panel-soft);
}
.badge-ok { color: var(--ok); border-color: rgba(52, 211, 153, 0.45); background: rgba(16, 185, 129, 0.14); }
.badge-warn { color: var(--warn); border-color: rgba(251, 191, 36, 0.45); background: rgba(245, 158, 11, 0.14); }
.badge-bad { color: var(--bad); border-color: rgba(248, 113, 113, 0.45); background: rgba(239, 68, 68, 0.14); }
.notice {
  padding: 11px 14px; border-radius: 10px; font-size: 0.86rem; margin-bottom: 12px;
  border: 1px solid var(--border); background: var(--panel-soft);
}
.notice-warn { border-color: rgba(251, 191, 36, 0.45); background: rgba(245, 158, 11, 0.12); color: #fde68a; }
.notice-bad { border-color: rgba(248, 113, 113, 0.45); background: rgba(239, 68, 68, 0.12); color: #fecaca; }
.notice-ok { border-color: rgba(52, 211, 153, 0.45); background: rgba(16, 185, 129, 0.12); color: #a7f3d0; }
.q-box {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 12px; padding: 13px 15px; margin-bottom: 12px;
}
.q-prompt { font-weight: 600; margin-bottom: 8px; line-height: 1.45; }
.opt {
  display: flex; align-items: flex-start; gap: 8px; padding: 6px 8px;
  border-radius: 8px; cursor: pointer; font-size: 0.88rem;
}
.opt:hover { background: rgba(56, 189, 248, 0.08); }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 0.83rem; }
th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: middle; }
th { color: var(--muted); font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; }
.num { text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }
input[type="text"], input[type="number"], select {
  background: #0d1526; color: var(--text); border: 1px solid var(--border);
  border-radius: 8px; padding: 7px 10px; font-size: 0.84rem; width: 100%;
}
label.fld { display: flex; flex-direction: column; gap: 4px; font-size: 0.78rem; color: var(--muted); }
.row-actions { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.badge-info { color: #7dd3fc; border-color: rgba(56, 189, 248, 0.45); background: rgba(14, 165, 233, 0.14); }
.timer-pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px;
  border-radius: 999px; font-size: 0.78rem; font-weight: 700;
  border: 1px solid rgba(56, 189, 248, 0.45); background: rgba(14, 165, 233, 0.14);
  color: #bae6fd; font-variant-numeric: tabular-nums;
}
.timer-pill.urgent { border-color: rgba(248, 113, 113, 0.55); background: rgba(239, 68, 68, 0.18); color: #fecaca; }
.promo-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 10px; }
/* Vault Defense (Mode 2 Ujian Promosi) — Tactical 2D Arena */
.vd-kpi-grid {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px;
  margin-bottom: 6px;
}
.vd-kpi-grid .kpi {
  padding: 6px 10px; border-radius: 10px;
}
.vd-kpi-grid .kpi-lbl { font-size: 0.64rem; letter-spacing: 0.05em; }
.vd-kpi-grid .kpi-val { font-size: 0.96rem; margin-top: 2px; }
.vd-kpi-sub { font-size: 0.65rem; color: var(--muted); margin-top: 1px; }
.vd-vault-bar {
  width: 100%; height: 4px; border-radius: 999px; margin-top: 4px;
  background: var(--panel); border: 1px solid var(--border); overflow: hidden;
}
.vd-vault-bar-fill {
  height: 100%; border-radius: 999px; background: var(--ok); transition: width 0.25s ease;
}
.vd-vault-bar-fill.is-warn { background: var(--warn); }
.vd-vault-bar-fill.is-bad { background: var(--bad); }
.vd-promo-compact {
  margin-bottom: 6px; gap: 6px;
}
.vd-promo-compact .kpi {
  padding: 5px 10px; border-radius: 10px;
}
.vd-promo-compact .kpi-lbl { font-size: 0.62rem; }
.vd-promo-compact .kpi-val { font-size: 0.9rem; margin-top: 1px; }
.vd-guide {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 10px; padding: 6px 11px; margin-bottom: 6px;
}
.vd-guide > summary {
  cursor: pointer; font-size: 0.76rem; font-weight: 700; color: var(--text);
  list-style: none; display: flex; align-items: center; justify-content: space-between;
  gap: 8px; user-select: none;
}
.vd-guide > summary::-webkit-details-marker { display: none; }
.vd-guide > summary::after {
  content: "+"; font-size: 0.95rem; color: var(--muted); line-height: 1;
}
.vd-guide[open] > summary::after { content: "−"; }
.vd-guide[open] > summary { margin-bottom: 8px; }
.vd-guide-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 10px;
  font-size: 0.74rem; color: var(--text); line-height: 1.4;
}
.vd-guide-item {
  padding: 6px 8px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--panel);
}
.vd-guide-item strong { color: var(--accent); }
.vd-board-wrap {
  border: 1px solid var(--border); border-radius: 13px;
  background:
    radial-gradient(circle at 50% 0%, rgba(248, 113, 113, 0.10) 0%, transparent 44%),
    radial-gradient(circle at 50% 100%, rgba(52, 211, 153, 0.10) 0%, transparent 46%),
    linear-gradient(180deg, rgba(15, 23, 42, 0.96), var(--bg));
  padding: 8px 10px 9px; margin: 6px 0 8px;
  overflow: hidden;
  box-shadow: inset 0 1px 0 rgba(148, 163, 184, 0.1), 0 8px 24px rgba(2, 6, 23, 0.35);
}
.vd-flow-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 6px; font-size: 0.68rem; color: var(--muted); margin-bottom: 6px;
}
.vd-flow-left, .vd-flow-right {
  display: inline-flex; flex-wrap: wrap; align-items: center; gap: 6px;
}
.vd-flow-pill {
  display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px;
  border-radius: 999px; border: 1px solid var(--border); background: var(--panel-soft);
  font-weight: 700; color: var(--text); font-size: 0.64rem; letter-spacing: 0.02em;
}
.vd-flow-pill.spawn { border-color: rgba(248, 113, 113, 0.45); color: var(--bad); }
.vd-flow-pill.vault { border-color: rgba(52, 211, 153, 0.45); color: var(--ok); }
.vd-phase-pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 8px; border-radius: 999px;
  font-size: 0.64rem; font-weight: 800; letter-spacing: 0.03em;
  border: 1px solid rgba(56, 189, 248, 0.55);
  background: rgba(14, 165, 233, 0.18); color: #bae6fd;
}
.vd-sfx-btn {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; border-radius: 999px;
  font-family: inherit; font-size: 0.64rem; font-weight: 700;
  border: 1px solid var(--border); background: var(--panel-soft);
  color: var(--muted); cursor: pointer;
  transition: border-color 0.14s ease, color 0.14s ease, background-color 0.14s ease;
}
.vd-sfx-btn:hover { border-color: var(--accent); color: var(--text); }
.vd-sfx-btn.is-on {
  border-color: rgba(52, 211, 153, 0.55);
  background: rgba(16, 185, 129, 0.16);
  color: var(--ok);
}
.vd-lane-head {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 10px; margin-bottom: 0;
}
.vd-lane-lbl {
  position: relative;
  width: 100%; font-family: inherit; text-align: left;
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  padding: 4px 8px;
  border-radius: 10px 10px 0 0;
  border: 1px solid rgba(248, 113, 113, 0.34);
  border-left: 2px solid rgba(248, 113, 113, 0.42);
  border-right: 2px solid rgba(248, 113, 113, 0.42);
  border-top: 2px solid rgba(248, 113, 113, 0.72);
  border-bottom: none;
  background: linear-gradient(180deg, rgba(239, 68, 68, 0.20) 0%, rgba(17, 26, 46, 0.92) 100%);
  font-size: 0.72rem; font-weight: 800;
  color: var(--text); min-width: 0; overflow: hidden;
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
  box-shadow: inset 0 6px 14px -8px rgba(248, 113, 113, 0.58);
}
.vd-lane-lbl:hover:not(:disabled),
.vd-lane-lbl:focus-visible:not(:disabled) {
  outline: none;
  border-color: var(--bad);
  box-shadow: 0 0 0 1px rgba(248, 113, 113, 0.55), inset 0 8px 16px -6px rgba(248, 113, 113, 0.68);
}
.vd-lane-lbl:disabled {
  cursor: not-allowed; opacity: 0.65;
}
.vd-lane-id {
  display: inline-flex; align-items: center; gap: 5px; min-width: 0;
  font-variant-numeric: tabular-nums; letter-spacing: 0.04em;
}
.vd-portal-svg {
  width: 24px; height: 14px; flex-shrink: 0; display: block;
}
.vd-lane-threat {
  font-size: 0.62rem; font-weight: 700; color: var(--muted);
  padding: 1px 6px; border-radius: 999px;
  border: 1px solid var(--border); background: var(--panel);
  white-space: nowrap; flex-shrink: 0;
}
.vd-lane-threat.is-alert {
  color: var(--bad); border-color: rgba(248, 113, 113, 0.55);
  background: rgba(239, 68, 68, 0.16);
}
.vd-grid {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 10px; row-gap: 0;
}
.vd-cell {
  position: relative;
  min-width: 0; min-height: 78px;
  border-radius: 0;
  border-top: 1px dashed rgba(56, 189, 248, 0.16);
  border-bottom: none;
  border-left: 2px solid rgba(148, 163, 184, 0.24);
  border-right: 2px solid rgba(148, 163, 184, 0.24);
  background-color: var(--panel);
  padding: 4px 5px;
  display: flex; flex-direction: column;
  justify-content: center; align-items: stretch;
  font-size: 0.74rem; overflow: hidden;
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease;
}
.vd-cell::after {
  content: ""; position: absolute; top: 0; bottom: 0; left: 50%;
  width: 2px; transform: translateX(-50%);
  background: linear-gradient(180deg, rgba(56, 189, 248, 0.10), rgba(56, 189, 248, 0.04) 50%, rgba(52, 211, 153, 0.12));
  pointer-events: none; z-index: 0;
}
.vd-row-spawn {
  border-top: 2px solid rgba(248, 113, 113, 0.65);
  border-left-color: rgba(248, 113, 113, 0.34);
  border-right-color: rgba(248, 113, 113, 0.34);
  background:
    repeating-linear-gradient(-45deg, rgba(239, 68, 68, 0.05) 0 6px, transparent 6px 14px),
    linear-gradient(180deg, rgba(239, 68, 68, 0.14) 0%, rgba(239, 68, 68, 0.03) 55%, var(--panel) 100%);
  box-shadow: inset 0 8px 14px -10px rgba(248, 113, 113, 0.52);
}
.vd-row-mid {
  background:
    linear-gradient(90deg, rgba(56, 189, 248, 0.07) 0%, transparent 7%, transparent 93%, rgba(56, 189, 248, 0.07) 100%),
    repeating-linear-gradient(180deg, rgba(148, 163, 184, 0.04) 0 1px, transparent 1px 20px),
    var(--panel);
}
.vd-row-vault {
  border-radius: 0 0 6px 6px;
  border-bottom: 2px solid rgba(52, 211, 153, 0.62);
  border-left-color: rgba(52, 211, 153, 0.38);
  border-right-color: rgba(52, 211, 153, 0.38);
  background:
    linear-gradient(90deg, rgba(52, 211, 153, 0.08) 0%, transparent 7%, transparent 93%, rgba(52, 211, 153, 0.08) 100%),
    linear-gradient(0deg, rgba(16, 185, 129, 0.16) 0%, rgba(56, 189, 248, 0.06) 48%, var(--panel) 100%);
  box-shadow: inset 0 -10px 18px -12px rgba(52, 211, 153, 0.55);
}
.vd-row-vault::after {
  background: linear-gradient(180deg, rgba(56, 189, 248, 0.14), rgba(52, 211, 153, 0.42));
}
.vd-conduit-bridge {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 10px; height: 7px; pointer-events: none;
}
.vd-conduit-line {
  width: 6px; height: 100%; margin: 0 auto;
  background: linear-gradient(180deg, rgba(52, 211, 153, 0.72), rgba(56, 189, 248, 0.85));
  box-shadow: 0 0 8px rgba(52, 211, 153, 0.55);
  border-radius: 1px;
}
.vd-cell-interactive {
  cursor: pointer; user-select: none;
}
.vd-cell-deploy-valid {
  box-shadow: inset 0 0 0 1px rgba(56, 189, 248, 0.28), inset 0 0 16px rgba(56, 189, 248, 0.08);
}
.vd-cell-act-deploy:hover,
.vd-cell-act-deploy:focus-visible {
  outline: none;
  box-shadow: inset 0 0 0 1.5px rgba(56, 189, 248, 0.78), inset 0 0 18px rgba(56, 189, 248, 0.18);
}
.vd-cell-act-strike:hover,
.vd-cell-act-strike:focus-visible {
  outline: none;
  box-shadow: inset 0 0 0 1.5px rgba(248, 113, 113, 0.78), inset 0 0 16px rgba(239, 68, 68, 0.18);
}
.vd-cell-act-remove:hover,
.vd-cell-act-remove:focus-visible {
  outline: none;
  box-shadow: inset 0 0 0 1.5px rgba(251, 191, 36, 0.72), inset 0 0 16px rgba(251, 191, 36, 0.14);
}
.vd-cell-disabled {
  cursor: not-allowed;
}
.vd-cell-pos {
  position: absolute; top: 3px; left: 5px;
  color: var(--muted); font-size: 0.56rem; font-weight: 600;
  opacity: 0.38; pointer-events: none; z-index: 2;
  white-space: nowrap; font-variant-numeric: tabular-nums;
}
.vd-strike-badge {
  position: absolute; top: 3px; right: 4px; z-index: 5;
  display: none; align-items: center;
  font-size: 0.58rem; font-weight: 800; padding: 1px 5px; border-radius: 999px;
  border: 1px solid rgba(248, 113, 113, 0.8);
  background: rgba(127, 29, 29, 0.92); color: #fecaca;
  white-space: nowrap; font-variant-numeric: tabular-nums;
  box-shadow: 0 2px 6px rgba(2, 6, 23, 0.5);
}
.vd-strike-target .vd-strike-badge { display: inline-flex; }
.vd-sight-overlay {
  position: absolute; inset: 0; pointer-events: none; z-index: 1;
}
.vd-sight-origin::before,
.vd-sight-pass::before,
.vd-sight-target::before {
  content: ""; position: absolute; left: 50%; transform: translateX(-50%);
  width: 2px;
  background: linear-gradient(180deg, rgba(52, 211, 153, 0.72), rgba(45, 212, 191, 0.42));
  box-shadow: 0 0 8px rgba(52, 211, 153, 0.42);
}
.vd-sight-origin::before { top: 0; bottom: 50%; }
.vd-sight-pass::before { top: 0; bottom: 0; }
.vd-sight-target::before { top: 50%; bottom: 0; }
.vd-sight-ghost.vd-sight-origin::before,
.vd-sight-ghost.vd-sight-pass::before,
.vd-sight-ghost.vd-sight-target::before,
.vd-sight-hover::before {
  background: repeating-linear-gradient(180deg, rgba(56, 189, 248, 0.78) 0 5px, transparent 5px 10px);
  box-shadow: 0 0 6px rgba(56, 189, 248, 0.35);
}
.vd-sight-hover::before {
  content: ""; position: absolute; left: 50%; transform: translateX(-50%);
  top: 0; bottom: 0; width: 2px; pointer-events: none; z-index: 1;
}
.vd-sight-target::after,
.vd-sight-same::after {
  content: ""; position: absolute; left: 50%; top: 50%;
  width: 40px; height: 40px; transform: translate(-50%, -50%);
  border-radius: 999px; border: 1.5px dashed rgba(52, 211, 153, 0.62);
  box-shadow: 0 0 10px rgba(52, 211, 153, 0.25);
}
.vd-sight-ghost.vd-sight-target::after,
.vd-sight-ghost.vd-sight-same::after {
  border-color: rgba(56, 189, 248, 0.72);
  box-shadow: 0 0 10px rgba(56, 189, 248, 0.28);
}
.vd-strike-lane-active {
  box-shadow: inset 0 0 0 1px rgba(248, 113, 113, 0.38), inset 0 0 22px rgba(239, 68, 68, 0.08);
}
.vd-strike-target {
  box-shadow: inset 0 0 0 2px rgba(248, 113, 113, 0.82), inset 0 0 22px rgba(239, 68, 68, 0.25) !important;
}
.vd-strike-target .vd-enemy,
.vd-strike-target .vd-enemy-heavy {
  border-color: var(--bad);
  box-shadow: 0 0 12px rgba(239, 68, 68, 0.44);
}
.vd-cell-stage {
  flex: 1; display: flex; align-items: center; justify-content: center;
  position: relative; z-index: 2; width: 100%; min-width: 0;
}
.vd-cell-empty {
  width: 100%; height: 100%; min-height: 62px;
  display: flex; align-items: center; justify-content: center;
  position: relative;
}
.vd-floor-socket {
  width: 30px; height: 30px; border-radius: 999px;
  border: 1px dashed rgba(148, 163, 184, 0.16);
  display: flex; align-items: center; justify-content: center;
  opacity: 0.48; transition: border-color 0.15s ease, opacity 0.15s ease, transform 0.15s ease;
}
.vd-cell-deploy-valid .vd-floor-socket {
  border-color: rgba(56, 189, 248, 0.55);
  opacity: 0.92;
  background: rgba(56, 189, 248, 0.06);
}
.vd-corridor-chevron { width: 15px; height: 11px; display: block; color: var(--muted); }
.vd-unit-list {
  display: flex; flex-direction: row; flex-wrap: wrap;
  align-items: center; justify-content: center;
  gap: 4px; width: 100%; min-width: 0; position: relative; z-index: 2;
}
.vd-unit-card {
  position: relative;
  display: flex; flex-direction: column; align-items: center;
  gap: 2px; padding: 3px 6px 4px;
  border-radius: 9px; border: 1px solid var(--border);
  min-width: 70px; max-width: 100%;
  box-shadow: 0 3px 10px rgba(2, 6, 23, 0.34);
}
.vd-sprite-wrap {
  position: relative; width: 46px; height: 46px;
  display: flex; align-items: center; justify-content: center;
}
.vd-sprite-svg { width: 44px; height: 44px; display: block; }
.vd-unit-list.is-multi .vd-unit-card { min-width: 54px; padding: 2px 4px 3px; }
.vd-unit-list.is-multi .vd-sprite-wrap { width: 34px; height: 34px; }
.vd-unit-list.is-multi .vd-sprite-svg { width: 32px; height: 32px; }
.vd-unit-foot {
  width: 100%; display: flex; flex-direction: column; gap: 2px; align-items: stretch;
}
.vd-unit-meta {
  display: flex; align-items: center; justify-content: space-between; gap: 4px;
  font-size: 0.59rem; font-weight: 700; line-height: 1;
  font-variant-numeric: tabular-nums; white-space: nowrap;
}
.vd-unit-hp-txt { color: var(--text); }
.vd-role-pill {
  display: inline-flex; align-items: center;
  padding: 1px 4px; border-radius: 999px;
  font-size: 0.55rem; font-weight: 800; line-height: 1;
  border: 1px solid var(--border); background: rgba(11, 17, 32, 0.58);
  color: var(--text); white-space: nowrap;
}
.vd-enemy {
  background: radial-gradient(circle at 50% 35%, rgba(239, 68, 68, 0.24), rgba(15, 23, 42, 0.88));
  border-color: rgba(248, 113, 113, 0.48);
}
.vd-enemy .vd-role-pill { border-color: rgba(248, 113, 113, 0.5); color: #fecdd3; }
.vd-enemy-heavy {
  background: radial-gradient(circle at 50% 35%, rgba(245, 158, 11, 0.26), rgba(69, 26, 3, 0.65));
  border-color: rgba(251, 191, 36, 0.62);
}
.vd-enemy-heavy .vd-role-pill { border-color: rgba(251, 191, 36, 0.55); color: #fde68a; }
.vd-defender {
  background: radial-gradient(circle at 50% 35%, rgba(16, 185, 129, 0.22), rgba(15, 23, 42, 0.88));
  border-color: rgba(52, 211, 153, 0.5);
}
.vd-defender .vd-role-pill { border-color: rgba(52, 211, 153, 0.48); color: #a7f3d0; }
.vd-defender-barrier {
  background: radial-gradient(circle at 50% 35%, rgba(56, 189, 248, 0.22), rgba(12, 74, 110, 0.45));
  border-color: rgba(56, 189, 248, 0.54);
}
.vd-defender-barrier .vd-role-pill { border-color: rgba(56, 189, 248, 0.5); color: #bae6fd; }
.vd-hp-bar {
  width: 100%; height: 4px; border-radius: 999px;
  background: var(--bg); overflow: hidden;
  border: 1px solid rgba(148, 163, 184, 0.16);
}
.vd-hp-fill { height: 100%; border-radius: 999px; transition: width 0.2s ease; }
.vd-enemy .vd-hp-fill { background: var(--bad); }
.vd-enemy-heavy .vd-hp-fill { background: var(--warn); }
.vd-defender .vd-hp-fill { background: var(--ok); }
.vd-defender-barrier .vd-hp-fill { background: var(--accent); }
.vd-queued-preview {
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
  padding: 3px 6px; border-radius: 9px;
  border: 1.5px dashed var(--accent);
  background: rgba(56, 189, 248, 0.12); color: var(--accent);
  font-size: 0.59rem; font-weight: 800; min-width: 66px;
}
.vd-queued-preview .vd-sprite-svg { width: 34px; height: 34px; opacity: 0.85; }
.vd-queued-text { white-space: nowrap; }
.vd-hover-ghost {
  position: absolute; inset: 4px; z-index: 4;
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
  border-radius: 8px; border: 1.5px dashed var(--accent);
  background: rgba(56, 189, 248, 0.12); color: #bae6fd;
  font-size: 0.58rem; font-weight: 800; letter-spacing: 0.02em;
  pointer-events: none; opacity: 0.88;
}
.vd-hover-ghost .vd-sprite-svg { width: 36px; height: 36px; opacity: 0.8; }
/* Next-turn threat arrow */
.vd-threat-arrow {
  position: absolute; bottom: 1px; left: 50%; transform: translateX(-50%);
  display: inline-flex; align-items: center; gap: 2px;
  pointer-events: none; z-index: 4;
  color: var(--bad); font-size: 0.54rem; font-weight: 800; line-height: 1;
  animation: vd-threat-bob 1.4s ease-in-out infinite;
}
.vd-threat-arrow svg { width: 16px; height: 11px; display: block; }
.vd-threat-arrow.is-clash { color: var(--warn); }
.vd-threat-arrow.is-vault {
  color: #fecaca;
  animation-duration: 0.9s;
}
.vd-threat-tag {
  padding: 0 3px; border-radius: 4px;
  background: rgba(127, 29, 29, 0.92);
  border: 1px solid rgba(248, 113, 113, 0.72);
  font-variant-numeric: tabular-nums;
}
/* Ambient idle life animations (transform/opacity only) */
@keyframes vd-idle-intruder {
  0%, 100% { transform: translateY(0); }
  50% { transform: translateY(-3px); }
}
@keyframes vd-idle-breaker {
  0%, 100% { transform: scale(1, 1); }
  50% { transform: scale(1.045, 0.965); }
}
@keyframes vd-idle-radar {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes vd-idle-barrier {
  0%, 100% { opacity: 0.55; transform: translateY(0); }
  50% { opacity: 1; transform: translateY(-1.2px); }
}
@keyframes vd-idle-portal {
  0%, 100% { opacity: 0.42; transform: scale(0.92); }
  50% { opacity: 0.96; transform: scale(1.08); }
}
@keyframes vd-idle-vault-core {
  0%, 100% { opacity: 0.6; transform: scale(0.92); }
  50% { opacity: 1; transform: scale(1.1); }
}
@keyframes vd-threat-bob {
  0%, 100% { transform: translate(-50%, 0); opacity: 0.75; }
  50% { transform: translate(-50%, 2px); opacity: 1; }
}
.vd-ambient-intruder .vd-sprite-wrap { animation: vd-idle-intruder 2.2s ease-in-out infinite; }
.vd-ambient-breaker .vd-sprite-wrap { animation: vd-idle-breaker 1.9s ease-in-out infinite; }
.vd-sentinel-radar {
  transform-box: fill-box; transform-origin: center;
  animation: vd-idle-radar 4.6s linear infinite;
}
.vd-barrier-arc { animation: vd-idle-barrier 2.3s ease-in-out infinite; }
.vd-portal-pulse {
  transform-box: fill-box; transform-origin: center;
  animation: vd-idle-portal 2.4s ease-in-out infinite;
}
.vd-vault-core-glow {
  transform-box: fill-box; transform-origin: center;
  animation: vd-idle-vault-core 2.6s ease-in-out infinite;
}
.vd-vault-wall.is-bad .vd-vault-core-glow { animation-duration: 1.05s; }
/* Combat FX & Sequenced Playback */
@keyframes vd-fx-hit {
  0% { transform: translateX(0); opacity: 1; }
  20% { transform: translateX(-4px); opacity: 0.68; }
  42% { transform: translateX(4px); opacity: 1; }
  66% { transform: translateX(-2px); opacity: 0.8; }
  100% { transform: translateX(0); opacity: 1; }
}
@keyframes vd-fx-hitstop {
  0% { transform: scale(1); opacity: 1; }
  28% { transform: scale(1.08); opacity: 0.72; }
  55% { transform: scale(0.97); opacity: 1; }
  100% { transform: scale(1); opacity: 1; }
}
@keyframes vd-fx-recoil {
  0% { transform: translateY(0) scale(1); }
  28% { transform: translateY(5px) scale(0.94); }
  100% { transform: translateY(0) scale(1); }
}
@keyframes vd-fx-advance {
  0% { opacity: 0.45; transform: translateY(-28px); }
  100% { opacity: 1; transform: translateY(0); }
}
@keyframes vd-fx-lunge {
  0% { transform: translateY(0); }
  40% { transform: translateY(10px) scale(1.04); }
  100% { transform: translateY(0); }
}
@keyframes vd-fx-spawn {
  0% { opacity: 0; transform: translateY(-14px) scale(0.84); }
  100% { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes vd-fx-deploy {
  0% { opacity: 0; transform: translateY(-18px) scale(0.76); }
  68% { opacity: 1; transform: translateY(2px) scale(1.05); }
  100% { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes vd-fx-beam {
  0% { opacity: 0; transform: translateX(-50%) scaleY(0.15); }
  20% { opacity: 1; transform: translateX(-50%) scaleY(1); }
  70% { opacity: 0.85; transform: translateX(-50%) scaleY(1); }
  100% { opacity: 0; transform: translateX(-50%) scaleY(1); }
}
@keyframes vd-spark-burst {
  0% { opacity: 1; transform: translate(-50%, -50%) scale(1); }
  100% { opacity: 0; transform: translate(calc(-50% + var(--sx, 14px)), calc(-50% + var(--sy, -14px))) scale(0.2); }
}
@keyframes vd-fx-vault-heal {
  0% { transform: scale(1); }
  40% { transform: scale(1.015); }
  100% { transform: scale(1); }
}
@keyframes vd-fx-vault-dmg {
  0% { transform: translateX(0); }
  20% { transform: translateX(-5px); }
  40% { transform: translateX(5px); }
  62% { transform: translateX(-3px); }
  82% { transform: translateX(2px); }
  100% { transform: translateX(0); }
}
@keyframes vd-fx-float-up {
  0% { opacity: 0; transform: translate(-50%, 6px) scale(0.86); }
  22% { opacity: 1; transform: translate(-50%, -4px) scale(1); }
  78% { opacity: 1; transform: translate(-50%, -12px) scale(1); }
  100% { opacity: 0; transform: translate(-50%, -22px) scale(0.95); }
}
.vd-fx-hit { animation: vd-fx-hit 0.34s ease-out; }
.vd-fx-hitstop { animation: vd-fx-hitstop 0.24s ease-out; }
.vd-fx-recoil { animation: vd-fx-recoil 0.26s ease-out; }
.vd-fx-advance { animation: vd-fx-advance 0.32s cubic-bezier(0.22, 1, 0.36, 1); }
.vd-fx-lunge { animation: vd-fx-lunge 0.30s ease-out; }
.vd-fx-spawn { animation: vd-fx-spawn 0.38s ease-out; }
.vd-fx-deploy { animation: vd-fx-deploy 0.34s ease-out; }
.vd-fx-beam {
  position: absolute; top: 0; bottom: 0; left: 50%; width: 4px;
  border-radius: 999px; pointer-events: none; z-index: 3;
  transform: translateX(-50%); transform-origin: center;
  animation: vd-fx-beam 0.36s ease-out forwards;
}
.vd-fx-beam.is-strike {
  width: 5px;
  background: linear-gradient(180deg, #fecaca, rgba(248, 113, 113, 0.95), rgba(251, 191, 36, 0.8));
  box-shadow: 0 0 14px rgba(248, 113, 113, 0.8);
}
.vd-fx-beam.is-sentinel {
  width: 3px;
  background: linear-gradient(180deg, #a7f3d0, rgba(52, 211, 153, 0.95), rgba(45, 212, 191, 0.78));
  box-shadow: 0 0 12px rgba(52, 211, 153, 0.75);
}
.vd-fx-sparks {
  position: absolute; left: 50%; top: 50%; width: 1px; height: 1px;
  pointer-events: none; z-index: 6;
}
.vd-spark {
  position: absolute; left: 0; top: 0;
  width: 5px; height: 5px; border-radius: 999px;
  background: var(--warn);
  box-shadow: 0 0 6px var(--warn);
  animation: vd-spark-burst 0.38s ease-out forwards;
}
.vd-fx-sparks.is-strike .vd-spark { background: #fca5a5; box-shadow: 0 0 6px #f87171; }
.vd-fx-sparks.is-sentinel .vd-spark { background: #6ee7b7; box-shadow: 0 0 6px #34d399; }
.vd-fx-sparks.is-clash .vd-spark { background: #fde68a; box-shadow: 0 0 6px #fbbf24; }
.vd-fx-sparks.is-vault .vd-spark { background: #fecaca; box-shadow: 0 0 8px #ef4444; }
.vd-fx-float {
  position: absolute; left: 50%; top: 18%; z-index: 7;
  pointer-events: none; padding: 2px 6px; border-radius: 999px;
  font-size: 0.68rem; font-weight: 800; line-height: 1.2;
  white-space: nowrap; font-variant-numeric: tabular-nums;
  border: 1px solid var(--border); background: rgba(11, 17, 32, 0.94);
  box-shadow: 0 2px 8px rgba(2, 6, 23, 0.6);
  animation: vd-fx-float-up 0.58s ease-out forwards;
}
.vd-fx-float.is-dmg { color: #fecaca; border-color: rgba(248, 113, 113, 0.8); }
.vd-fx-float.is-heal { color: #a7f3d0; border-color: rgba(52, 211, 153, 0.8); }
.vd-fx-float.is-warn { color: #fde68a; border-color: rgba(251, 191, 36, 0.8); }
/* Vault Core Wall */
.vd-vault-wall {
  position: relative;
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 8px; margin-top: 0; padding: 6px 10px; border-radius: 10px;
  border: 1px solid rgba(52, 211, 153, 0.48);
  border-top: 2px solid rgba(56, 189, 248, 0.58);
  background:
    repeating-linear-gradient(90deg, rgba(56, 189, 248, 0.05) 0 12px, transparent 12px 24px),
    linear-gradient(90deg, rgba(16, 185, 129, 0.14) 0%, rgba(14, 165, 233, 0.16) 50%, rgba(16, 185, 129, 0.14) 100%),
    var(--panel-soft);
  box-shadow: inset 0 2px 10px rgba(56, 189, 248, 0.16);
}
.vd-vault-wall.vd-fx-vault-heal {
  animation: vd-fx-vault-heal 0.45s ease-out;
  box-shadow: 0 0 0 2px rgba(52, 211, 153, 0.68), inset 0 0 18px rgba(16, 185, 129, 0.3);
}
.vd-vault-wall.vd-fx-vault-dmg {
  animation: vd-fx-vault-dmg 0.42s ease-out;
  box-shadow: 0 0 0 2px rgba(248, 113, 113, 0.78), inset 0 0 18px rgba(239, 68, 68, 0.34);
}
.vd-vault-wall .vd-fx-float { top: 8%; }
.vd-vault-wall.is-warn { border-color: rgba(251, 191, 36, 0.55); border-top-color: var(--warn); }
.vd-vault-wall.is-bad { border-color: rgba(248, 113, 113, 0.62); border-top-color: var(--bad); }
.vd-vault-wall-left { display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; }
.vd-vault-door-svg { width: 50px; height: 28px; flex-shrink: 0; display: block; }
.vd-vault-meta { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.vd-vault-title {
  font-size: 0.74rem; font-weight: 800; letter-spacing: 0.05em;
  color: var(--ok); text-transform: uppercase;
}
.vd-vault-wall.is-warn .vd-vault-title { color: var(--warn); }
.vd-vault-wall.is-bad .vd-vault-title { color: var(--bad); }
.vd-vault-sub { font-size: 0.64rem; color: var(--muted); }
.vd-vault-hp-box { display: flex; flex-direction: column; align-items: flex-end; gap: 3px; min-width: 112px; }
.vd-vault-hp-val { font-size: 0.72rem; font-weight: 800; color: var(--text); font-variant-numeric: tabular-nums; white-space: nowrap; }
.vd-vault-hp-box .vd-vault-bar { margin-top: 0; height: 5px; }
/* Tactical Tool Dock (Quick Bar) */
.vd-tool-dock {
  display: flex; flex-direction: column; gap: 6px;
  padding: 8px 10px; border-radius: 12px;
  border: 1px solid var(--border);
  background: var(--panel-soft);
  margin-bottom: 8px;
}
.vd-ap-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 8px; padding: 0; border: none; background: transparent; margin: 0;
  font-size: 0.76rem; font-weight: 700; color: var(--text);
}
.vd-ap-left { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.vd-ap-bar.is-empty { color: var(--warn); }
.vd-ap-pips { display: inline-flex; align-items: center; gap: 5px; }
.vd-ap-pip {
  width: 12px; height: 12px; border-radius: 999px;
  border: 1px solid var(--accent); background: var(--accent);
  box-shadow: 0 0 6px rgba(56, 189, 248, 0.45);
  transition: 0.15s ease;
}
.vd-ap-pip.spent {
  background: transparent; border-color: var(--muted); box-shadow: none; opacity: 0.5;
}
.vd-palette-row {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
}
.vd-tool-group {
  display: flex; flex-wrap: wrap; align-items: center; gap: 5px; flex: 1; min-width: 0;
}
.vd-tool-btn {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 6px 10px; border-radius: 8px;
  font-family: inherit; font-size: 0.74rem; font-weight: 700;
  border: 1px solid var(--border); background: var(--panel); color: var(--text);
  cursor: pointer; white-space: nowrap;
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease;
}
.vd-tool-btn:hover:not(:disabled) { border-color: var(--accent); }
.vd-tool-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.vd-tool-btn.is-active {
  border-color: var(--accent);
  background: rgba(56, 189, 248, 0.18);
  color: #f0f9ff;
  box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.45), inset 0 0 10px rgba(56, 189, 248, 0.12);
}
.vd-tool-btn.is-active.is-strike {
  border-color: var(--bad);
  background: rgba(239, 68, 68, 0.18);
  color: #fef2f2;
  box-shadow: 0 0 0 1px rgba(248, 113, 113, 0.48), inset 0 0 10px rgba(239, 68, 68, 0.14);
}
.vd-tool-btn.is-active.is-sentinel {
  border-color: var(--ok);
  background: rgba(16, 185, 129, 0.18);
  color: #ecfdf5;
  box-shadow: 0 0 0 1px rgba(52, 211, 153, 0.48), inset 0 0 10px rgba(16, 185, 129, 0.14);
}
.vd-tool-btn .vd-cost-pill {
  font-size: 0.62rem; font-weight: 800; color: var(--muted);
  padding: 1px 4px; border-radius: 999px; border: 1px solid var(--border);
  background: rgba(11, 17, 32, 0.55); font-variant-numeric: tabular-nums;
}
.vd-palette-exec {
  display: flex; align-items: center; gap: 6px; margin-left: auto;
}
.vd-palette-exec .btn { padding: 6px 12px; font-size: 0.76rem; white-space: nowrap; }
.vd-tool-hint {
  font-size: 0.68rem; color: var(--muted); line-height: 1.3; margin: 0;
}
.vd-queue {
  display: inline-flex; flex-wrap: wrap; gap: 5px; align-items: center;
  min-height: 22px; flex: 1; justify-content: flex-end;
}
.vd-q-chip {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 2px 8px; border-radius: 999px; font-size: 0.68rem; font-weight: 700;
  border: 1px solid rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.14);
  color: var(--text); cursor: pointer; transition: 0.12s ease;
}
.vd-q-chip:hover { border-color: var(--bad); color: var(--bad); }
.vd-q-num {
  display: inline-flex; align-items: center; justify-content: center;
  width: 15px; height: 15px; border-radius: 999px;
  background: var(--accent); color: var(--bg); font-size: 0.6rem; font-weight: 800;
}
/* Collapsible classic dropdown controls (kept for compatibility) */
.vd-adv-controls {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 10px; padding: 6px 11px; margin-bottom: 8px;
}
.vd-adv-controls > summary {
  cursor: pointer; font-size: 0.74rem; font-weight: 700; color: var(--muted);
  list-style: none; display: flex; align-items: center; justify-content: space-between;
  user-select: none;
}
.vd-adv-controls > summary::-webkit-details-marker { display: none; }
.vd-adv-controls > summary::after { content: "+"; font-size: 0.92rem; line-height: 1; }
.vd-adv-controls[open] > summary::after { content: "−"; }
.vd-adv-controls[open] > summary { margin-bottom: 8px; color: var(--text); }
.vd-controls {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.vd-ctrl-group {
  background: var(--panel); border: 1px solid var(--border);
  border-radius: 9px; padding: 9px 10px;
  display: flex; flex-direction: column; gap: 6px; min-width: 0;
}
.vd-ctrl-title {
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  font-size: 0.72rem; font-weight: 800; text-transform: uppercase;
  letter-spacing: 0.04em; color: var(--text);
}
.vd-ctrl-cost {
  font-size: 0.64rem; font-weight: 700; color: var(--accent);
  text-transform: none; letter-spacing: 0;
}
.vd-strike-row { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
.vd-strike-btn {
  display: flex; flex-direction: column; align-items: center; gap: 1px;
  padding: 6px 4px; min-width: 0; text-align: center; font-size: 0.74rem;
}
.vd-strike-btn small { font-size: 0.62rem; font-weight: 600; color: var(--muted); }
.vd-deploy-fields { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
.vd-hint { font-size: 0.68rem; color: var(--muted); line-height: 1.3; margin: 0; }
.vd-hint.warn { color: var(--warn); }
.vd-hint.ok { color: var(--ok); }
.vd-log {
  background: var(--panel-soft); border: 1px solid var(--border); border-radius: 10px;
  padding: 8px 10px; font-size: 0.74rem; color: var(--text); margin-top: 6px;
}
.vd-log-head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 6px; margin-bottom: 6px;
}
.vd-log-list {
  list-style: none; margin: 0; padding: 0;
  display: flex; flex-direction: column; gap: 4px;
}
.vd-log-item {
  display: flex; align-items: flex-start; gap: 7px;
  padding: 4px 7px; border-radius: 6px; border: 1px solid var(--border);
  border-left: 3px solid var(--border); background: var(--panel); line-height: 1.34;
}
.vd-log-dmg { border-left-color: var(--bad); background: rgba(239, 68, 68, 0.08); }
.vd-log-atk { border-left-color: var(--accent); background: rgba(56, 189, 248, 0.07); }
.vd-log-def { border-left-color: var(--ok); background: rgba(16, 185, 129, 0.07); }
.vd-log-wave { border-left-color: var(--warn); background: rgba(245, 158, 11, 0.08); }
.vd-log-tag {
  flex-shrink: 0; font-size: 0.6rem; font-weight: 800; text-transform: uppercase;
  padding: 1px 5px; border-radius: 999px; border: 1px solid var(--border);
  background: var(--panel-soft); color: var(--muted); margin-top: 1px;
}
.vd-log-dmg .vd-log-tag { color: var(--bad); border-color: rgba(248, 113, 113, 0.45); }
.vd-log-atk .vd-log-tag { color: var(--accent); border-color: rgba(56, 189, 248, 0.45); }
.vd-log-def .vd-log-tag { color: var(--ok); border-color: rgba(52, 211, 153, 0.45); }
.vd-log-wave .vd-log-tag { color: var(--warn); border-color: rgba(251, 191, 36, 0.45); }
.rv-grid {
  display: grid; gap: 8px; margin: 12px auto; max-width: 460px;
}
.rv-cell {
  min-height: 58px; border-radius: 10px; border: 1px solid var(--border);
  background: var(--panel-soft); color: var(--text); font-weight: 700;
  font-size: 0.88rem; cursor: pointer; transition: 0.12s ease;
  display: flex; align-items: center; justify-content: center; padding: 6px;
}
.rv-cell:hover:not(:disabled) { border-color: var(--accent); transform: translateY(-1px); }
.rv-cell:disabled { opacity: 0.55; cursor: not-allowed; }
.rv-target { background: rgba(16, 185, 129, 0.22); border-color: rgba(52, 211, 153, 0.65); color: #d1fae5; }
.rv-anomaly { background: rgba(239, 68, 68, 0.22); border-color: rgba(248, 113, 113, 0.65); color: #fee2e2; }
.rv-done { background: rgba(56, 189, 248, 0.16); border-color: rgba(56, 189, 248, 0.45); color: #7dd3fc; }
/* Panel Testing (Debug Mode) */
.dbg-card {
  border-color: rgba(251, 191, 36, 0.38);
  background: linear-gradient(180deg, rgba(24, 31, 48, 0.96), rgba(17, 26, 46, 0.96));
}
.dbg-header {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 10px;
}
.dbg-note {
  margin: 6px 0 0; font-size: 0.8rem; color: var(--muted); line-height: 1.4;
}
.dbg-note code { color: #cbd5e1; }
.dbg-feedback { margin-top: 10px; }
.dbg-feedback .notice { margin-bottom: 0; font-size: 0.82rem; padding: 9px 12px; }
.dbg-step {
  border-top: 1px solid var(--border); margin-top: 14px; padding-top: 14px;
}
.dbg-step-title {
  margin: 0 0 10px; font-size: 0.72rem; font-weight: 700;
  text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted);
}
.dbg-target-row {
  display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 10px;
}
.dbg-summary-strip {
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px;
  padding: 9px 12px; border-radius: 10px; background: #0d1526;
  border: 1px solid var(--border); margin-top: 10px; font-size: 0.8rem;
}
.dbg-stat {
  display: inline-flex; align-items: center; gap: 6px; color: var(--text);
}
.dbg-stat-lbl { color: var(--muted); font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; }
.dbg-quick-grid {
  display: grid; grid-template-columns: minmax(0, 0.95fr) minmax(0, 1.35fr); gap: 12px;
}
.dbg-subcard {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 11px; padding: 12px 14px;
}
.dbg-subcard-title {
  margin: 0 0 8px; font-size: 0.84rem; font-weight: 700; color: #f1f5f9;
}
.dbg-subcard-desc {
  margin: 0 0 10px; font-size: 0.76rem; color: var(--muted); line-height: 1.4;
}
.dbg-stack-actions {
  display: flex; flex-direction: column; gap: 8px; align-items: flex-start;
}
.dbg-btn-sm { padding: 6px 11px; font-size: 0.78rem; }
.dbg-preset-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px;
}
.dbg-preset-btn {
  display: flex; flex-direction: column; align-items: flex-start; gap: 3px;
  text-align: left; padding: 9px 11px; border-radius: 9px;
  border: 1px solid var(--border); background: #0f182c; color: var(--text);
  cursor: pointer; transition: 0.15s ease; width: 100%;
}
.dbg-preset-btn:hover { border-color: var(--accent); background: rgba(56, 189, 248, 0.07); }
.dbg-preset-title { font-size: 0.83rem; font-weight: 700; color: #f8fafc; }
.dbg-preset-sub { font-size: 0.72rem; color: var(--muted); line-height: 1.3; }
.dbg-advanced-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; align-items: start;
}
.dbg-inline-form {
  display: flex; gap: 8px; align-items: stretch;
}
.dbg-inline-form select { flex: 1; min-width: 0; }
.dbg-inline-form .btn { flex-shrink: 0; }
.dbg-details > summary {
  cursor: pointer; font-size: 0.84rem; font-weight: 700; color: #f1f5f9;
  list-style: none; display: flex; align-items: center; justify-content: space-between;
  user-select: none;
}
.dbg-details > summary::-webkit-details-marker { display: none; }
.dbg-details > summary::after {
  content: "+"; font-size: 1rem; color: var(--muted); line-height: 1;
}
.dbg-details[open] > summary::after { content: "−"; }
.dbg-details[open] > summary { margin-bottom: 10px; }
.dbg-custom-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-bottom: 10px;
}
.dbg-checks {
  display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; justify-content: space-between;
}
.dbg-check-label {
  display: inline-flex; align-items: center; gap: 6px; font-size: 0.8rem; color: var(--text); cursor: pointer;
}
@media (max-width: 900px) {
  .vd-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .vd-controls { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 768px) {
  .dbg-quick-grid, .dbg-advanced-grid { grid-template-columns: 1fr; }
  .vd-controls, .vd-guide-grid { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .wrap { padding: 10px 8px 32px; }
  .topbar { padding: 10px 12px; margin-bottom: 12px; }
  .card { padding: 12px; }
  .vd-board-wrap { padding: 6px 6px 7px; }
  .vd-lane-head, .vd-grid, .vd-conduit-bridge { column-gap: 6px; }
  .vd-lane-lbl { padding: 4px 5px; font-size: 0.68rem; gap: 3px; }
  .vd-portal-svg { width: 18px; height: 11px; }
  .vd-cell { min-height: 70px; padding: 3px; }
  .vd-cell-empty { min-height: 54px; }
  .vd-unit-card { min-width: 54px; padding: 2px 4px 3px; }
  .vd-sprite-wrap { width: 34px; height: 34px; }
  .vd-sprite-svg { width: 32px; height: 32px; }
  .vd-unit-list.is-multi .vd-sprite-wrap { width: 28px; height: 28px; }
  .vd-unit-list.is-multi .vd-sprite-svg { width: 26px; height: 26px; }
  .vd-unit-meta { font-size: 0.54rem; gap: 2px; }
  .vd-role-pill { font-size: 0.5rem; padding: 1px 3px; }
  .vd-cell-pos { font-size: 0.5rem; }
  .vd-strike-badge { font-size: 0.5rem; padding: 1px 4px; }
  .vd-vault-wall { padding: 5px 8px; gap: 6px; }
  .vd-vault-door-svg { width: 42px; height: 24px; }
  .vd-vault-title { font-size: 0.68rem; }
  .vd-vault-hp-box { min-width: 82px; }
  .vd-palette-row { flex-direction: column; align-items: stretch; }
  .vd-tool-group { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .vd-tool-btn { justify-content: center; padding: 6px 6px; font-size: 0.72rem; }
  .vd-palette-exec { margin-left: 0; width: 100%; }
  .vd-palette-exec .btn { flex: 1; }
  .vd-queue { justify-content: flex-start; width: 100%; }
  .vd-strike-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .rv-cell { min-height: 48px; font-size: 0.82rem; }
  .dbg-target-row, .dbg-preset-grid, .dbg-custom-grid { grid-template-columns: 1fr; }
  .dbg-inline-form { flex-direction: column; }
}
@media (max-width: 440px) {
  .vd-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px; }
  .vd-kpi-grid .kpi { padding: 5px 8px; }
  .vd-kpi-grid .kpi-val { font-size: 0.88rem; }
  .vd-deploy-fields { grid-template-columns: 1fr; }
  .vd-lane-head, .vd-grid, .vd-conduit-bridge { column-gap: 4px; }
  .vd-lane-lbl { padding: 4px 3px; font-size: 0.64rem; justify-content: center; }
  .vd-lane-threat { display: none; }
  .vd-cell { min-height: 64px; padding: 2px; border-left-width: 1.5px; border-right-width: 1.5px; }
  .vd-cell-empty { min-height: 48px; }
  .vd-unit-card { min-width: 44px; padding: 2px 3px; }
  .vd-sprite-wrap { width: 28px; height: 28px; }
  .vd-sprite-svg { width: 26px; height: 26px; }
  .vd-unit-meta { font-size: 0.5rem; flex-direction: column; gap: 1px; }
  .vd-queued-preview { min-width: 44px; font-size: 0.5rem; padding: 2px; }
  .vd-queued-preview .vd-sprite-svg { width: 24px; height: 24px; }
  .vd-hover-ghost .vd-sprite-svg { width: 26px; height: 26px; }
  .vd-vault-sub { display: none; }
  .vd-vault-hp-box { min-width: 72px; }
  .vd-flow-pill { font-size: 0.58rem; padding: 2px 5px; }
  .vd-strike-btn { padding: 6px 3px; font-size: 0.7rem; }
}
@media (prefers-reduced-motion: reduce) {
  .vd-ambient-intruder .vd-sprite-wrap,
  .vd-ambient-breaker .vd-sprite-wrap,
  .vd-sentinel-radar,
  .vd-barrier-arc,
  .vd-portal-pulse,
  .vd-vault-core-glow,
  .vd-threat-arrow,
  .vd-fx-hit,
  .vd-fx-hitstop,
  .vd-fx-recoil,
  .vd-fx-advance,
  .vd-fx-lunge,
  .vd-fx-spawn,
  .vd-fx-deploy,
  .vd-fx-beam,
  .vd-spark,
  .vd-fx-vault-heal,
  .vd-fx-vault-dmg,
  .vd-fx-float {
    animation: none !important;
    transition: none !important;
  }
  .vd-fx-sparks { display: none; }
  .vd-fx-beam { opacity: 0.45; }
  .vd-fx-float { transform: translate(-50%, 0); }
}
#toast { margin-bottom: 12px; }
"""


_OFFICE_JS = r"""
(() => {
  const bootEl = document.getElementById("office-boot");
  if (!bootEl) return;
  const boot = JSON.parse(bootEl.textContent || "{}");
  const csrf = boot.csrf || "";
  const toastEl = document.getElementById("toast");
  const rootEl = document.getElementById("office-root");

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;"
  }[c]));

  const rp = (n) => {
    const val = Number(n || 0);
    const sign = val < 0 ? "-" : "";
    return `${sign}Rp\u00a0${Math.abs(Math.trunc(val)).toLocaleString("id-ID")}`;
  };

  const showToast = (msg, kind = "ok") => {
    if (!toastEl) return;
    if (!msg) { toastEl.innerHTML = ""; return; }
    const cls = kind === "bad" ? "notice-bad" : (kind === "warn" ? "notice-warn" : "notice-ok");
    toastEl.innerHTML = `<div class="notice ${cls}">${esc(msg)}</div>`;
  };

  const api = async (path, method = "GET", body = null) => {
    const headers = { "Accept": "application/json" };
    if (method !== "GET") {
      headers["Content-Type"] = "application/json";
      headers["X-Office-CSRF"] = csrf;
    }
    const resp = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      body: body ? JSON.stringify({ ...body, csrf_token: csrf }) : null,
    });
    let data = {};
    try { data = await resp.json(); } catch (_) {}
    if (resp.status === 401) {
      window.location.href = "/work/";
      throw new Error("Sesi berakhir");
    }
    if (!resp.ok || data.ok === false) {
      const err = new Error(data.error || `Permintaan gagal (HTTP ${resp.status}).`);
      if (data.state) err.state = data.state;
      throw err;
    }
    return data;
  };

  const statusBadge = (st) => {
    const s = String(st || "");
    if (s === "PERMANENT" || s === "PAID" || s === "ELIGIBLE") return `<span class="badge badge-ok">${esc(s)}</span>`;
    if (s === "PROBATION" || s === "PENDING_HRD" || s === "PENDING_PHASE2" || s === "IN_PROGRESS" || s === "PENDING_HRD_APPROVAL") {
      return `<span class="badge badge-warn">${esc(s)}</span>`;
    }
    if (s === "EXAM_IN_PROGRESS" || s === "DEBUG_SKIPPED") return `<span class="badge badge-info">${esc(s)}</span>`;
    if (s === "TEST_FAILED" || s === "TERMINATED" || s === "RESIGNED" || s === "COOLDOWN") {
      return `<span class="badge badge-bad">${esc(s)}</span>`;
    }
    return `<span class="badge">${esc(s || "-")}</span>`;
  };

  const renderQuestions = (items, formId, submitLabel) => {
    const blocks = (items || []).map((q, idx) => {
      const opts = (q.options || []).map((o) => `
        <label class="opt">
          <input type="radio" name="q_${esc(q.id)}" value="${esc(o.key)}" required />
          <span><strong>${esc(o.key)}.</strong> ${esc(o.label)}</span>
        </label>
      `).join("");
      return `
        <div class="q-box">
          <div class="q-prompt">${idx + 1}. ${esc(q.prompt)}</div>
          ${opts}
        </div>
      `;
    }).join("");
    return `<form id="${esc(formId)}">${blocks}<button type="submit" class="btn btn-primary">${esc(submitLabel)}</button></form>`;
  };

  const collectAnswers = (form, items) => {
    const ans = {};
    for (const q of items || []) {
      const checked = form.querySelector(`input[name="q_${CSS.escape(q.id)}"]:checked`);
      if (!checked) return null;
      ans[q.id] = checked.value;
    }
    return ans;
  };

  let activeTimerId = null;
  let vdQueue = [];
  let vdStateKey = "";
  let vdDeployUnit = "sentinel";
  let vdDeployLane = 0;
  let vdDeployRow = 0;
  let vdActiveTool = "strike";
  let vdGuideOpen = false;
  let vdAdvControlsOpen = false;
  let vdPendingFx = null;
  let vdFxTimerId = null;
  let vdPlaybackActive = false;
  let vdPlaybackTimers = [];
  let vdAudioCtx = null;
  let vdSoundEnabled = false;
  try {
    vdSoundEnabled = localStorage.getItem("celeste_office_vd_sfx") === "1";
  } catch (_) {}
  let rapidInFlight = false;

  const vdPrefersReducedMotion = () => {
    try {
      return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    } catch (_) {
      return false;
    }
  };

  const vdGetAudioCtx = () => {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return null;
      if (!vdAudioCtx) vdAudioCtx = new Ctx();
      if (vdAudioCtx.state === "suspended") vdAudioCtx.resume().catch(() => {});
      return vdAudioCtx;
    } catch (_) {
      return null;
    }
  };

  const vdTone = (ctx, opts) => {
    const now = ctx.currentTime + (opts.delay || 0);
    const dur = opts.dur || 0.1;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = opts.type || "sine";
    osc.frequency.setValueAtTime(opts.freq || 440, now);
    if (opts.endFreq) {
      osc.frequency.exponentialRampToValueAtTime(Math.max(20, opts.endFreq), now + dur);
    }
    const peak = opts.vol || 0.08;
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(peak, now + Math.min(0.014, dur * 0.25));
    gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + dur + 0.02);
  };

  const vdNoiseHit = (ctx, delay = 0, dur = 0.09, vol = 0.07) => {
    const now = ctx.currentTime + delay;
    const len = Math.max(1, Math.floor(ctx.sampleRate * dur));
    const buf = ctx.createBuffer(1, len, ctx.sampleRate);
    const data = buf.getChannelData(0);
    for (let i = 0; i < len; i += 1) data[i] = (Math.random() * 2 - 1) * (1 - i / len);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    const filter = ctx.createBiquadFilter();
    filter.type = "bandpass";
    filter.frequency.setValueAtTime(920, now);
    filter.Q.setValueAtTime(1.1, now);
    const gain = ctx.createGain();
    gain.gain.setValueAtTime(vol, now);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + dur);
    src.connect(filter);
    filter.connect(gain);
    gain.connect(ctx.destination);
    src.start(now);
    src.stop(now + dur + 0.02);
  };

  const vdPlaySfx = (kind) => {
    if (!vdSoundEnabled) return;
    try {
      const ctx = vdGetAudioCtx();
      if (!ctx) return;
      if (kind === "ui") {
        vdTone(ctx, { type: "triangle", freq: 620, endFreq: 740, dur: 0.045, vol: 0.04 });
      } else if (kind === "strike") {
        vdTone(ctx, { type: "sawtooth", freq: 960, endFreq: 170, dur: 0.16, vol: 0.055 });
        vdTone(ctx, { type: "triangle", freq: 520, endFreq: 110, dur: 0.14, vol: 0.05, delay: 0.015 });
      } else if (kind === "sentinel") {
        vdTone(ctx, { type: "square", freq: 1280, endFreq: 480, dur: 0.075, vol: 0.032 });
        vdTone(ctx, { type: "triangle", freq: 1120, endFreq: 390, dur: 0.08, vol: 0.04, delay: 0.085 });
      } else if (kind === "deploy") {
        vdTone(ctx, { type: "sine", freq: 160, endFreq: 52, dur: 0.14, vol: 0.095 });
        vdTone(ctx, { type: "triangle", freq: 640, endFreq: 860, dur: 0.09, vol: 0.045, delay: 0.05 });
      } else if (kind === "hit") {
        vdNoiseHit(ctx, 0, 0.09, 0.075);
        vdTone(ctx, { type: "sine", freq: 135, endFreq: 48, dur: 0.1, vol: 0.08 });
      } else if (kind === "repair") {
        vdTone(ctx, { type: "triangle", freq: 523.25, dur: 0.11, vol: 0.06, delay: 0 });
        vdTone(ctx, { type: "triangle", freq: 659.25, dur: 0.12, vol: 0.06, delay: 0.07 });
        vdTone(ctx, { type: "sine", freq: 783.99, dur: 0.18, vol: 0.065, delay: 0.14 });
      } else if (kind === "vault_hit") {
        vdTone(ctx, { type: "sawtooth", freq: 240, endFreq: 140, dur: 0.13, vol: 0.065, delay: 0 });
        vdTone(ctx, { type: "sawtooth", freq: 210, endFreq: 120, dur: 0.15, vol: 0.06, delay: 0.12 });
      } else if (kind === "spawn") {
        vdTone(ctx, { type: "sine", freq: 110, endFreq: 230, dur: 0.12, vol: 0.055 });
        vdTone(ctx, { type: "triangle", freq: 220, endFreq: 125, dur: 0.14, vol: 0.04, delay: 0.1 });
      } else if (kind === "stage_clear") {
        const notes = [523.25, 659.25, 783.99, 1046.5];
        notes.forEach((f, idx) => {
          vdTone(ctx, { type: "triangle", freq: f, dur: idx === 3 ? 0.28 : 0.11, vol: 0.065, delay: idx * 0.08 });
        });
      }
    } catch (_) {}
  };

  const vdCancelPlayback = () => {
    vdPlaybackTimers.forEach((id) => clearTimeout(id));
    vdPlaybackTimers = [];
    vdPlaybackActive = false;
  };

  const vdActionCost = (act) => {
    if (!act) return 0;
    if (act.type === "repair") return 2;
    if (act.type === "strike" || act.type === "deploy") return 1;
    return 0;
  };

  const vdEnemyMaxHp = (kind, stage, curHp) => {
    const s = Number(stage || 1);
    const hp = Number(curHp || 0);
    if (kind === "breaker") return Math.max(hp, 4 + Math.max(0, s - 1));
    return Math.max(hp, 2 + Math.floor(s / 2));
  };

  const vdDefenderMaxHp = (kind, curHp) => {
    const hp = Number(curHp || 0);
    if (kind === "barrier") return Math.max(hp, 5);
    return Math.max(hp, 2);
  };

  const vdLogMeta = (line) => {
    const s = String(line || "").toLowerCase();
    if (s.includes("menyerang brankas") || s.includes("hancur") || s.includes("waktu ujian")) {
      return { cls: "vd-log-dmg", tag: "Bahaya" };
    }
    if (s.includes("gelombang baru") || s.includes("stage ")) {
      return { cls: "vd-log-wave", tag: "Stage" };
    }
    if (s.includes("pasang ") || s.includes("repair brankas") || s.includes("menahan ")) {
      return { cls: "vd-log-def", tag: "Brankas" };
    }
    if (s.includes("strike ") || s.includes("sentinel ")) {
      return { cls: "vd-log-atk", tag: "Serang" };
    }
    return { cls: "", tag: "Info" };
  };

  const vdSpriteSvg = (kind) => {
    if (kind === "intruder") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <rect x="16" y="6" width="4" height="7" rx="2" fill="#7f1d1d" stroke="#f87171" stroke-width="1"/>
        <rect x="28" y="6" width="4" height="7" rx="2" fill="#7f1d1d" stroke="#f87171" stroke-width="1"/>
        <circle cx="18" cy="6.5" r="2.2" fill="#fda4af" opacity="0.9"/>
        <circle cx="30" cy="6.5" r="2.2" fill="#fda4af" opacity="0.9"/>
        <polygon points="24,43 6,21 15,14 24,19 33,14 42,21" fill="#991b1b" stroke="#f87171" stroke-width="1.7" stroke-linejoin="round"/>
        <polygon points="24,39 13,22 24,13 35,22" fill="#ef4444" stroke="#fda4af" stroke-width="1.2" stroke-linejoin="round"/>
        <polygon points="24,34 18,24 24,20 30,24" fill="#450a0a"/>
        <rect x="18" y="25" width="12" height="3.2" rx="1.6" fill="#fecdd3"/>
        <circle cx="24" cy="26.6" r="1.9" fill="#fb7185"/>
        <line x1="10" y1="21" x2="17" y2="25" stroke="#fda4af" stroke-width="1.4" stroke-linecap="round"/>
        <line x1="38" y1="21" x2="31" y2="25" stroke="#fda4af" stroke-width="1.4" stroke-linecap="round"/>
      </svg>`;
    }
    if (kind === "breaker") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <rect x="4" y="8" width="10" height="30" rx="3" fill="#451a03" stroke="#b91c1c" stroke-width="1.5"/>
        <rect x="34" y="8" width="10" height="30" rx="3" fill="#451a03" stroke="#b91c1c" stroke-width="1.5"/>
        <line x1="6" y1="14" x2="13" y2="14" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="6" y1="20" x2="13" y2="20" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="6" y1="26" x2="13" y2="26" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="6" y1="32" x2="13" y2="32" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="35" y1="14" x2="42" y2="14" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="35" y1="20" x2="42" y2="20" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="35" y1="26" x2="42" y2="26" stroke="#ea580c" stroke-width="1.5"/>
        <line x1="35" y1="32" x2="42" y2="32" stroke="#ea580c" stroke-width="1.5"/>
        <rect x="12" y="9" width="24" height="26" rx="4" fill="#9a3412" stroke="#fb923c" stroke-width="1.7"/>
        <polygon points="9,33 39,33 34,44 24,41 14,44" fill="#b91c1c" stroke="#fbbf24" stroke-width="1.5" stroke-linejoin="round"/>
        <polygon points="17,34 24,40 31,34" fill="#ea580c"/>
        <rect x="16" y="14" width="16" height="14" rx="3" fill="#7c2d12" stroke="#fbbf24" stroke-width="1.4"/>
        <circle cx="24" cy="21" r="4.5" fill="#fb923c"/>
        <circle cx="24" cy="21" r="2.2" fill="#fde68a"/>
        <rect x="22" y="27" width="4" height="9" rx="1.5" fill="#fbbf24" stroke="#7c2d12" stroke-width="0.9"/>
      </svg>`;
    }
    if (kind === "sentinel") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <polygon points="15,12 33,12 39,18 39,34 33,40 15,40 9,34 9,18" fill="#064e3b" stroke="#34d399" stroke-width="1.7" stroke-linejoin="round"/>
        <rect x="16.5" y="4" width="5.5" height="16" rx="2" fill="#0f766e" stroke="#5eead4" stroke-width="1.4"/>
        <rect x="26" y="4" width="5.5" height="16" rx="2" fill="#0f766e" stroke="#5eead4" stroke-width="1.4"/>
        <rect x="17" y="3.2" width="4.5" height="3.2" rx="1" fill="#a7f3d0"/>
        <rect x="26.5" y="3.2" width="4.5" height="3.2" rx="1" fill="#a7f3d0"/>
        <circle cx="24" cy="26" r="10" fill="#0f766e" stroke="#5eead4" stroke-width="1.7"/>
        <g class="vd-sentinel-radar">
          <circle cx="24" cy="26" r="7.2" fill="none" stroke="#6ee7b7" stroke-width="1.2" stroke-dasharray="6 8" opacity="0.85"/>
          <line x1="24" y1="26" x2="24" y2="18.8" stroke="#a7f3d0" stroke-width="1.5" stroke-linecap="round"/>
        </g>
        <circle cx="24" cy="26" r="4.4" fill="#064e3b" stroke="#34d399" stroke-width="1.2"/>
        <circle cx="24" cy="26" r="2.2" fill="#a7f3d0"/>
        <line x1="11" y1="26" x2="14.5" y2="26" stroke="#34d399" stroke-width="1.5" stroke-linecap="round"/>
        <line x1="33.5" y1="26" x2="37" y2="26" stroke="#34d399" stroke-width="1.5" stroke-linecap="round"/>
      </svg>`;
    }
    if (kind === "barrier") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <g class="vd-barrier-arc">
          <path d="M8 16 Q24 3 40 16" fill="none" stroke="#bae6fd" stroke-width="2.5" stroke-linecap="round" opacity="0.92"/>
          <path d="M6 22 Q24 8 42 22" fill="none" stroke="#38bdf8" stroke-width="3.2" stroke-linecap="round"/>
          <path d="M10 26 Q24 15 38 26" fill="none" stroke="#67e8f9" stroke-width="2" stroke-linecap="round" opacity="0.85"/>
        </g>
        <rect x="5" y="25" width="38" height="11" rx="3" fill="#0c4a6e" stroke="#38bdf8" stroke-width="1.7"/>
        <rect x="13" y="28.5" width="22" height="4" rx="1.5" fill="#0369a1" stroke="#67e8f9" stroke-width="1"/>
        <rect x="5" y="20" width="8" height="19" rx="2.5" fill="#0369a1" stroke="#bae6fd" stroke-width="1.4"/>
        <rect x="35" y="20" width="8" height="19" rx="2.5" fill="#0369a1" stroke="#bae6fd" stroke-width="1.4"/>
        <circle cx="9" cy="24" r="2" fill="#bae6fd"/>
        <circle cx="39" cy="24" r="2" fill="#bae6fd"/>
      </svg>`;
    }
    return "";
  };

  const vdPortalGateSvg = () => `<svg class="vd-portal-svg" viewBox="0 0 28 16" aria-hidden="true" focusable="false">
    <path d="M3 14 V5 A11 4 0 0 1 25 5 V14" fill="rgba(239,68,68,0.18)" stroke="#f87171" stroke-width="1.6"/>
    <ellipse class="vd-portal-pulse" cx="14" cy="6.8" rx="7.6" ry="2.6" fill="#ef4444" opacity="0.7"/>
    <polyline points="9,10 14,13.6 19,10" fill="none" stroke="#fecdd3" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`;

  const vdCorridorChevronSvg = () => `<svg class="vd-corridor-chevron" viewBox="0 0 18 14" aria-hidden="true" focusable="false">
    <polyline points="4,2.5 9,7 14,2.5" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" opacity="0.45"/>
    <polyline points="4,7 9,11.5 14,7" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" opacity="0.82"/>
  </svg>`;

  const vdThreatArrowSvg = () => `<svg viewBox="0 0 16 11" aria-hidden="true" focusable="false">
    <line x1="8" y1="0" x2="8" y2="8" stroke="currentColor" stroke-width="1.7" stroke-dasharray="2.2 1.8"/>
    <polyline points="4,5.5 8,9.8 12,5.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
  </svg>`;

  const vdSparksHtml = (kind = "clash") => {
    const dirs = [
      [-18, -14], [18, -12], [-22, 6], [22, 8], [-10, 18], [12, 16],
    ];
    const dots = dirs.map(([dx, dy], idx) =>
      `<i class="vd-spark" style="--sx:${dx}px;--sy:${dy}px;animation-delay:${idx * 18}ms;"></i>`
    ).join("");
    return `<span class="vd-fx-sparks is-${esc(kind)}" aria-hidden="true">${dots}</span>`;
  };

  const vdVaultDoorSvg = (statusCls) => {
    const accent = statusCls === "is-bad" ? "#f87171" : (statusCls === "is-warn" ? "#fbbf24" : "#34d399");
    const core = statusCls === "is-bad" ? "#fecaca" : (statusCls === "is-warn" ? "#fde68a" : "#a7f3d0");
    return `<svg class="vd-vault-door-svg" viewBox="0 0 64 36" aria-hidden="true" focusable="false">
      <rect x="1.5" y="2" width="61" height="32" rx="5" fill="#0f172a" stroke="#38bdf8" stroke-width="1.8"/>
      <rect x="6" y="6" width="52" height="24" rx="3" fill="#17223a" stroke="${accent}" stroke-width="1.5"/>
      <line x1="6" y1="12" x2="18" y2="12" stroke="#38bdf8" stroke-width="1.4" opacity="0.72"/>
      <line x1="6" y1="24" x2="18" y2="24" stroke="#38bdf8" stroke-width="1.4" opacity="0.72"/>
      <line x1="46" y1="12" x2="58" y2="12" stroke="#38bdf8" stroke-width="1.4" opacity="0.72"/>
      <line x1="46" y1="24" x2="58" y2="24" stroke="#38bdf8" stroke-width="1.4" opacity="0.72"/>
      <circle class="vd-vault-core-glow" cx="32" cy="18" r="10.2" fill="none" stroke="${accent}" stroke-width="1.6" opacity="0.75"/>
      <circle cx="32" cy="18" r="8.2" fill="#0b1120" stroke="${accent}" stroke-width="1.8"/>
      <circle class="vd-vault-core-glow" cx="32" cy="18" r="4.1" fill="${accent}"/>
      <circle cx="32" cy="18" r="1.8" fill="${core}"/>
      <line x1="32" y1="9.5" x2="32" y2="13.5" stroke="${core}" stroke-width="1.5" stroke-linecap="round"/>
      <line x1="32" y1="22.5" x2="32" y2="26.5" stroke="${core}" stroke-width="1.5" stroke-linecap="round"/>
      <line x1="23.5" y1="18" x2="27.5" y2="18" stroke="${core}" stroke-width="1.5" stroke-linecap="round"/>
      <line x1="36.5" y1="18" x2="40.5" y2="18" stroke="${core}" stroke-width="1.5" stroke-linecap="round"/>
      <rect x="10" y="16" width="4" height="4" rx="1" fill="${accent}"/>
      <rect x="50" y="16" width="4" height="4" rx="1" fill="${accent}"/>
    </svg>`;
  };

  const vdEmptyFx = (key = "") => ({
    key,
    strikeLanes: new Set(),
    sentinelLanes: new Set(),
    hitEnemyIds: new Set(),
    recoilDefenderIds: new Set(),
    advancingEnemyIds: new Set(),
    lungingEnemyIds: new Set(),
    spawnedEnemyIds: new Set(),
    deployedDefenderIds: new Set(),
    hitDefenderIds: new Set(),
    cellFloats: {},
    cellSparks: {},
    vaultFx: "",
    vaultFloat: null,
    vaultSparks: "",
  });

  const vdPushCellFloat = (fx, lane, row, text, kind) => {
    const fKey = `${lane}:${row}`;
    if (!fx.cellFloats[fKey]) fx.cellFloats[fKey] = [];
    fx.cellFloats[fKey].push({ text, kind });
  };

  const vdBuildTurnPhases = (prevSnap, nextExam, submittedActions, examResult) => {
    const stageNum = Number(prevSnap.stage || 1);
    const maxVaultHp = Number(prevSnap.max_vault_hp || 10);
    let simVaultHp = Number(prevSnap.vault_hp || 0);
    let simEnemies = (prevSnap.enemies || []).map((e) => ({ ...e }));
    let simDefs = (prevSnap.defenders || []).map((d) => ({ ...d }));
    const cloneState = () => ({
      stage: stageNum,
      grid_lanes: Number(prevSnap.grid_lanes || 3),
      grid_rows: Number(prevSnap.grid_rows || 4),
      vault_hp: simVaultHp,
      max_vault_hp: maxVaultHp,
      active_enemies: simEnemies.map((e) => ({ ...e })),
      defenders: simDefs.map((d) => ({ ...d })),
    });

    const phases = [];

    // Fase 1: Aksi pemain (Strike / Deploy / Repair)
    const fx1 = vdEmptyFx("p1");
    let hasP1 = false;
    let p1HasStrike = false;
    let p1HasDeploy = false;
    let p1HasRepair = false;
    (submittedActions || []).forEach((act) => {
      if (!act) return;
      if (act.type === "strike") {
        hasP1 = true;
        p1HasStrike = true;
        const lane = Number(act.lane);
        fx1.strikeLanes.add(lane);
        const candidates = simEnemies.filter((e) => Number(e.lane) === lane);
        if (candidates.length) {
          const target = candidates.reduce((best, cur) => (Number(cur.row) < Number(best.row) ? cur : best));
          const tRow = Number(target.row);
          target.hp = Number(target.hp) - 3;
          fx1.cellSparks[`${lane}:${tRow}`] = "strike";
          vdPushCellFloat(fx1, lane, tRow, "-3", "dmg");
          if (target.hp <= 0) {
            simEnemies = simEnemies.filter((e) => e.id !== target.id);
          } else {
            fx1.hitEnemyIds.add(target.id);
          }
        }
      } else if (act.type === "deploy") {
        hasP1 = true;
        p1HasDeploy = true;
        const unit = act.unit === "barrier" ? "barrier" : "sentinel";
        const lane = Number(act.lane);
        const row = Number(act.row);
        const occupied = simDefs.some((d) => Number(d.lane) === lane && Number(d.row) === row)
          || simEnemies.some((e) => Number(e.lane) === lane && Number(e.row) === row);
        if (!occupied) {
          const tmpId = `TMP-D-${lane}-${row}-${simDefs.length}`;
          simDefs.push({ id: tmpId, kind: unit, lane, row, hp: unit === "barrier" ? 5 : 2 });
          fx1.deployedDefenderIds.add(tmpId);
        }
      } else if (act.type === "repair") {
        hasP1 = true;
        p1HasRepair = true;
        const before = simVaultHp;
        simVaultHp = Math.min(maxVaultHp, simVaultHp + 3);
        const diff = simVaultHp - before;
        fx1.vaultFx = "vd-fx-vault-heal";
        fx1.vaultFloat = { text: `+${diff || 3} HP`, kind: "heal" };
      }
    });
    if (hasP1) {
      phases.push({
        label: "Fase 1 · Aksi Pemain",
        dur: 340,
        snap: cloneState(),
        fx: fx1,
        sfx: p1HasStrike ? ["strike"] : (p1HasDeploy ? ["deploy"] : (p1HasRepair ? ["repair"] : [])),
      });
      if (p1HasStrike && p1HasDeploy) phases[phases.length - 1].sfx.push("deploy");
      if (p1HasRepair && !phases[phases.length - 1].sfx.includes("repair")) phases[phases.length - 1].sfx.push("repair");
    }

    // Fase 2: Tembakan otomatis Sentinel
    const fx2 = vdEmptyFx("p2");
    let hasP2 = false;
    simDefs.forEach((d) => {
      if (d.kind !== "sentinel") return;
      const dLane = Number(d.lane);
      const dRow = Number(d.row);
      const targets = simEnemies.filter((e) => Number(e.lane) === dLane && Number(e.row) >= dRow);
      if (targets.length) {
        hasP2 = true;
        fx2.sentinelLanes.add(dLane);
        fx2.recoilDefenderIds.add(d.id);
        const target = targets.reduce((best, cur) => (Number(cur.row) < Number(best.row) ? cur : best));
        const tRow = Number(target.row);
        target.hp = Number(target.hp) - 2;
        fx2.cellSparks[`${dLane}:${tRow}`] = "sentinel";
        vdPushCellFloat(fx2, dLane, tRow, "-2", "dmg");
        if (target.hp <= 0) {
          simEnemies = simEnemies.filter((e) => e.id !== target.id);
        } else {
          fx2.hitEnemyIds.add(target.id);
        }
      }
    });
    if (hasP2) {
      phases.push({
        label: "Fase 2 · Tembakan Sentinel",
        dur: 320,
        snap: cloneState(),
        fx: fx2,
        sfx: ["sentinel"],
      });
    }

    // Fase 3: Gerak & tabrakan musuh
    const fx3 = vdEmptyFx("p3");
    let hasP3 = false;
    let p3Hit = false;
    let p3VaultHit = false;
    let vaultLoss = 0;
    const survivors = [];
    const ordered = [...simEnemies].sort((a, b) => (Number(a.row) - Number(b.row)) || (Number(a.lane) - Number(b.lane)));
    ordered.forEach((e) => {
      const eLane = Number(e.lane);
      const eRow = Number(e.row);
      const eDmg = Number(e.dmg || 1);
      hasP3 = true;
      if (eRow === 0) {
        simVaultHp = Math.max(0, simVaultHp - eDmg);
        vaultLoss += eDmg;
        p3VaultHit = true;
        fx3.lungingEnemyIds.add(e.id);
        return;
      }
      const nextRow = eRow - 1;
      const blocker = simDefs.find((d) => Number(d.lane) === eLane && Number(d.row) === nextRow);
      if (blocker) {
        p3Hit = true;
        blocker.hp = Number(blocker.hp) - eDmg;
        fx3.lungingEnemyIds.add(e.id);
        fx3.cellSparks[`${eLane}:${nextRow}`] = "clash";
        vdPushCellFloat(fx3, eLane, nextRow, `-${eDmg}`, "warn");
        if (blocker.hp <= 0) {
          simDefs = simDefs.filter((d) => d.id !== blocker.id);
        } else {
          fx3.hitDefenderIds.add(blocker.id);
        }
        survivors.push(e);
      } else {
        e.row = nextRow;
        fx3.advancingEnemyIds.add(e.id);
        survivors.push(e);
      }
    });
    simEnemies = survivors;
    if (p3VaultHit) {
      fx3.vaultFx = "vd-fx-vault-dmg";
      fx3.vaultFloat = { text: `-${vaultLoss} HP`, kind: "dmg" };
      fx3.vaultSparks = "vault";
    }
    if (hasP3) {
      const sfx3 = [];
      if (p3Hit) sfx3.push("hit");
      if (p3VaultHit) sfx3.push("vault_hit");
      phases.push({
        label: p3VaultHit ? "Fase 3 · Brankas Terhantam!" : "Fase 3 · Gerak Musuh",
        dur: 380,
        snap: cloneState(),
        fx: fx3,
        sfx: sfx3,
      });
    }

    // Fase 4: FX final dari state otoritatif server (gelombang baru / ganti stage)
    const finalFx = vdEmptyFx(nextExam ? `${nextExam.exam_id || ""}:${nextExam.step_index ?? 0}` : "end");
    let spawnedAny = false;
    const stageCleared = Boolean(
      (examResult && examResult.exam_passed)
      || (nextExam && Number(nextExam.stage || 1) > Number(prevSnap.stage || 1))
    );
    if (nextExam) {
      const prevIds = new Set((prevSnap.enemies || []).map((e) => e.id));
      (nextExam.active_enemies || []).forEach((e) => {
        if (!prevIds.has(e.id)) {
          finalFx.spawnedEnemyIds.add(e.id);
          spawnedAny = true;
        }
      });
      if (stageCleared) {
        finalFx.vaultFx = "vd-fx-vault-heal";
        finalFx.vaultFloat = { text: `Stage ${nextExam.stage}!`, kind: "heal" };
      }
    }
    return { phases, finalFx, spawnedAny, stageCleared };
  };

  const vdBuildBoardHtml = (examLike, opts) => {
    const stageNum = Number(examLike.stage || 1);
    const gridRows = Number(examLike.grid_rows || 4);
    const gridLanes = Number(examLike.grid_lanes || 3);
    const enemies = examLike.active_enemies || [];
    const defenders = examLike.defenders || [];
    const maxVaultHp = Number(examLike.max_vault_hp || 10);
    const vaultHp = Number(examLike.vault_hp || 0);
    const vaultPct = Math.max(0, Math.min(100, Math.round((vaultHp / Math.max(1, maxVaultHp)) * 100)));
    const vaultBarCls = vaultPct <= 30 ? "is-bad" : (vaultPct <= 60 ? "is-warn" : "");

    const queue = opts.queue || [];
    const activeTool = opts.activeTool || "strike";
    const remAp = Number(opts.remAp ?? 0);
    const canFreezeAct = Boolean(opts.canFreezeAct);
    const isPlayback = Boolean(opts.isPlayback);
    const turnFx = opts.turnFx || null;
    const phaseLabel = opts.phaseLabel || "";
    const deployToolActive = !isPlayback && (activeTool === "sentinel" || activeTool === "barrier");

    const nearestEnemyRowByLane = {};
    for (let l = 0; l < gridLanes; l += 1) {
      const laneEnemies = enemies.filter((e) => Number(e.lane) === l);
      nearestEnemyRowByLane[l] = laneEnemies.length
        ? Math.min(...laneEnemies.map((e) => Number(e.row)))
        : null;
    }

    const sentinelSightMap = {};
    const markSight = (l, r, flags, isGhost) => {
      const key = `${l}:${r}`;
      if (!sentinelSightMap[key]) {
        sentinelSightMap[key] = { origin: false, pass: false, target: false, same: false, hasLive: false, hasGhost: false };
      }
      const entry = sentinelSightMap[key];
      if (flags.origin) entry.origin = true;
      if (flags.pass) entry.pass = true;
      if (flags.target) entry.target = true;
      if (flags.same) entry.same = true;
      if (isGhost) entry.hasGhost = true;
      else entry.hasLive = true;
    };
    const allSentinels = [
      ...defenders.filter((d) => d.kind === "sentinel").map((d) => ({ lane: Number(d.lane), row: Number(d.row), isGhost: false })),
      ...queue.filter((a) => a.type === "deploy" && a.unit === "sentinel").map((a) => ({ lane: Number(a.lane), row: Number(a.row), isGhost: true })),
    ];
    allSentinels.forEach((sn) => {
      const candidates = enemies.filter((e) => Number(e.lane) === sn.lane && Number(e.row) >= sn.row);
      if (!candidates.length) return;
      const tRow = Math.min(...candidates.map((e) => Number(e.row)));
      if (sn.row === tRow) {
        markSight(sn.lane, sn.row, { same: true }, sn.isGhost);
        return;
      }
      for (let r = sn.row; r <= tRow; r += 1) {
        if (r === sn.row) markSight(sn.lane, r, { origin: true }, sn.isGhost);
        else if (r === tRow) markSight(sn.lane, r, { target: true }, sn.isGhost);
        else markSight(sn.lane, r, { pass: true }, sn.isGhost);
      }
    });

    const cells = [];
    for (let r = gridRows - 1; r >= 0; r -= 1) {
      const rowCls = r === gridRows - 1 ? "vd-row-spawn" : (r === 0 ? "vd-row-vault" : "vd-row-mid");
      for (let l = 0; l < gridLanes; l += 1) {
        const eHere = enemies.filter((e) => Number(e.lane) === l && Number(e.row) === r);
        const dHere = defenders.filter((d) => Number(d.lane) === l && Number(d.row) === r);
        const qHere = queue.filter((a) => a.type === "deploy" && Number(a.lane) === l && Number(a.row) === r);
        const totalTokens = eHere.length + dHere.length + qHere.length;
        const multiCls = totalTokens > 1 ? " is-multi" : "";

        const eHtml = eHere.map((e, eIdx) => {
          const isHeavy = e.kind === "breaker";
          const eMax = vdEnemyMaxHp(e.kind, stageNum, e.hp);
          const ePct = Math.max(0, Math.min(100, Math.round((Number(e.hp || 0) / Math.max(1, eMax)) * 100)));
          const eKind = isHeavy ? "breaker" : "intruder";
          const eName = isHeavy ? "Breaker" : "Intruder";
          const ambientCls = isPlayback ? "" : (isHeavy ? " vd-ambient-breaker" : " vd-ambient-intruder");
          const idleDelay = `style="animation-delay:${((l * 0.27 + r * 0.19 + eIdx * 0.13) % 1.4).toFixed(2)}s;"`;
          const eFxCls = turnFx
            ? `${turnFx.hitEnemyIds.has(e.id) ? " vd-fx-hit vd-fx-hitstop" : ""}`
              + `${turnFx.spawnedEnemyIds.has(e.id) ? " vd-fx-spawn" : ""}`
              + `${turnFx.advancingEnemyIds.has(e.id) ? " vd-fx-advance" : ""}`
              + `${turnFx.lungingEnemyIds.has(e.id) ? " vd-fx-lunge" : ""}`
            : "";
          return `
            <div class="vd-unit-card ${isHeavy ? "vd-enemy-heavy" : "vd-enemy"}${ambientCls}${eFxCls}" title="${esc(eName)} · HP ${esc(e.hp)}/${esc(eMax)} · DMG ${esc(e.dmg)}">
              <div class="vd-sprite-wrap" ${isPlayback ? "" : idleDelay}>${vdSpriteSvg(eKind)}</div>
              <div class="vd-unit-foot">
                <div class="vd-hp-bar"><div class="vd-hp-fill" style="width:${ePct}%;"></div></div>
                <div class="vd-unit-meta"><span class="vd-unit-hp-txt">${esc(e.hp)}/${esc(eMax)}</span><span class="vd-role-pill">D${esc(e.dmg)}</span></div>
              </div>
            </div>`;
        }).join("");

        const dHtml = dHere.map((d) => {
          const isBarrier = d.kind === "barrier";
          const dMax = vdDefenderMaxHp(d.kind, d.hp);
          const dPct = Math.max(0, Math.min(100, Math.round((Number(d.hp || 0) / Math.max(1, dMax)) * 100)));
          const dKind = isBarrier ? "barrier" : "sentinel";
          const dName = isBarrier ? "Barrier" : "Sentinel";
          const dRole = isBarrier ? "BLK" : "D2";
          const dFxCls = turnFx
            ? `${turnFx.deployedDefenderIds.has(d.id) ? " vd-fx-deploy" : ""}`
              + `${turnFx.hitDefenderIds.has(d.id) ? " vd-fx-hit vd-fx-hitstop" : ""}`
              + `${turnFx.recoilDefenderIds.has(d.id) ? " vd-fx-recoil" : ""}`
            : "";
          return `
            <div class="vd-unit-card ${isBarrier ? "vd-defender-barrier" : "vd-defender"}${dFxCls}" title="${esc(dName)} · HP ${esc(d.hp)}/${esc(dMax)}">
              <div class="vd-sprite-wrap">${vdSpriteSvg(dKind)}</div>
              <div class="vd-unit-foot">
                <div class="vd-hp-bar"><div class="vd-hp-fill" style="width:${dPct}%;"></div></div>
                <div class="vd-unit-meta"><span class="vd-unit-hp-txt">${esc(d.hp)}/${esc(dMax)}</span><span class="vd-role-pill">${esc(dRole)}</span></div>
              </div>
            </div>`;
        }).join("");

        const qPreview = qHere.map((a) => {
          const qKind = a.unit === "barrier" ? "barrier" : "sentinel";
          const qName = qKind === "barrier" ? "Barrier" : "Sentinel";
          return `<div class="vd-queued-preview">${vdSpriteSvg(qKind)}<span class="vd-queued-text">${esc(qName)}</span></div>`;
        }).join("");

        const strikeBadge = (eHere.length > 0 && nearestEnemyRowByLane[l] === r)
          ? `<span class="vd-strike-badge" aria-hidden="true">-3 DMG</span>`
          : "";

        let threatHtml = "";
        if (!isPlayback && eHere.length > 0) {
          const totalDmg = eHere.reduce((sum, e) => sum + Number(e.dmg || 1), 0);
          if (r === 0) {
            threatHtml = `<span class="vd-threat-arrow is-vault" aria-hidden="true">${vdThreatArrowSvg()}<span class="vd-threat-tag">-${esc(totalDmg)}</span></span>`;
          } else {
            const hasBlockerBelow = defenders.some((d) => Number(d.lane) === l && Number(d.row) === r - 1)
              || queue.some((a) => a.type === "deploy" && Number(a.lane) === l && Number(a.row) === r - 1);
            threatHtml = `<span class="vd-threat-arrow ${hasBlockerBelow ? "is-clash" : "is-advance"}" aria-hidden="true">${vdThreatArrowSvg()}</span>`;
          }
        }

        const inner = (eHtml || dHtml || qPreview)
          ? `<div class="vd-unit-list${multiCls}">${eHtml}${dHtml}${qPreview}</div>`
          : `<div class="vd-cell-empty">${r === gridRows - 1 ? vdCorridorChevronSvg() : `<span class="vd-floor-socket" aria-hidden="true">${r > 0 ? vdCorridorChevronSvg() : ""}</span>`}</div>`;

        let cellAct = "";
        let cellStateCls = "";
        let cellTitle = "";
        if (!isPlayback) {
          if (qHere.length > 0) {
            if (canFreezeAct) {
              cellAct = "remove";
              cellStateCls = "vd-cell-interactive vd-cell-act-remove";
              cellTitle = `Klik untuk hapus antrean Deploy di J${l}·B${r}`;
            } else {
              cellStateCls = "vd-cell-disabled";
              cellTitle = "Layanan sedang dibekukan sementara.";
            }
          } else if (activeTool === "strike") {
            if (canFreezeAct && remAp >= 1 && (eHere.length > 0 || nearestEnemyRowByLane[l] !== null)) {
              cellAct = "strike";
              cellStateCls = "vd-cell-interactive vd-cell-act-strike";
              cellTitle = `Klik untuk Strike jalur J${l} (1 AP · 3 DMG ke musuh terdekat)`;
            } else if (eHere.length > 0) {
              cellStateCls = "vd-cell-disabled";
              cellTitle = !canFreezeAct ? "Layanan dibekukan sementara." : "AP habis — eksekusi giliran atau hapus aksi.";
            } else {
              cellTitle = `Jalur J${l} · Baris B${r}`;
            }
          } else if (r <= gridRows - 2 && dHere.length === 0 && eHere.length === 0) {
            if (canFreezeAct && remAp >= 1) {
              const tLabel = activeTool === "barrier" ? "Barrier" : "Sentinel";
              cellAct = "deploy";
              cellStateCls = `vd-cell-interactive vd-cell-act-deploy${deployToolActive ? " vd-cell-deploy-valid" : ""}`;
              cellTitle = `Klik untuk Deploy ${tLabel} di J${l}·B${r} (1 AP)`;
            } else {
              cellStateCls = "vd-cell-disabled";
              cellTitle = !canFreezeAct ? "Layanan dibekukan sementara." : "AP habis — eksekusi giliran atau hapus aksi.";
            }
          } else if (eHere.length > 0) {
            if (canFreezeAct && remAp >= 1) {
              cellAct = "strike";
              cellStateCls = "vd-cell-interactive vd-cell-act-strike";
              cellTitle = `Slot terisi musuh — klik untuk Strike J${l} (1 AP)`;
            } else {
              cellTitle = `Slot J${l}·B${r} berisi musuh.`;
            }
          } else {
            cellTitle = r === gridRows - 1
              ? "Gerbang Spawn musuh (tidak bisa Deploy di B3)"
              : `Slot J${l}·B${r} sudah ditempati unit pertahanan.`;
          }
        }

        const sightEntry = sentinelSightMap[`${l}:${r}`];
        let sightHtml = "";
        if (sightEntry) {
          const sClasses = ["vd-sight-overlay"];
          if (sightEntry.origin) sClasses.push("vd-sight-origin");
          if (sightEntry.pass) sClasses.push("vd-sight-pass");
          if (sightEntry.target) sClasses.push("vd-sight-target");
          if (sightEntry.same) sClasses.push("vd-sight-same");
          if (!sightEntry.hasLive && sightEntry.hasGhost) sClasses.push("vd-sight-ghost");
          sightHtml = `<span class="${sClasses.join(" ")}" aria-hidden="true"></span>`;
        }

        const interAttrs = cellAct ? `data-vd-cell-act="${cellAct}" role="button" tabindex="0"` : "";
        const hoverStrikeAttr = (!isPlayback && activeTool === "strike") ? `data-vd-strike-lane="${l}"` : "";
        let fxBeamHtml = "";
        let fxFloatHtml = "";
        let fxSparkHtml = "";
        if (turnFx) {
          if (turnFx.strikeLanes.has(l)) {
            fxBeamHtml = `<span class="vd-fx-beam is-strike" aria-hidden="true"></span>`;
          } else if (turnFx.sentinelLanes.has(l)) {
            fxBeamHtml = `<span class="vd-fx-beam is-sentinel" aria-hidden="true"></span>`;
          }
          const sparkKind = turnFx.cellSparks && turnFx.cellSparks[`${l}:${r}`];
          if (sparkKind) fxSparkHtml = vdSparksHtml(sparkKind);
          const floats = (turnFx.cellFloats && turnFx.cellFloats[`${l}:${r}`]) || [];
          fxFloatHtml = floats.map((f, fIdx) =>
            `<span class="vd-fx-float is-${esc(f.kind)}" style="top:${16 + fIdx * 18}%;" aria-hidden="true">${esc(f.text)}</span>`
          ).join("");
        }
        cells.push(`
          <div class="vd-cell ${rowCls} ${cellStateCls}" data-vd-cell-lane="${l}" data-vd-cell-row="${r}" ${hoverStrikeAttr} ${interAttrs} title="${esc(cellTitle)}">
            ${sightHtml}
            ${fxBeamHtml}
            ${fxSparkHtml}
            ${fxFloatHtml}
            <span class="vd-cell-pos">J${l}·B${r}</span>
            ${strikeBadge}
            <div class="vd-cell-stage">${inner}</div>
            ${threatHtml}
          </div>`);
      }
    }

    const laneHeaders = Array.from({ length: gridLanes }, (_, l) => {
      const cnt = enemies.filter((e) => Number(e.lane) === l).length;
      const alertCls = cnt > 0 ? " is-alert" : "";
      const laneStrikeDisabled = (isPlayback || !canFreezeAct || remAp < 1) ? "disabled" : "";
      const laneTitle = !canFreezeAct
        ? "Layanan sedang dibekukan sementara."
        : (remAp < 1
          ? "AP habis — eksekusi giliran atau hapus aksi dari antrean."
          : `Klik untuk Strike jalur J${l} (1 AP · 3 DMG ke musuh terdekat)`);
      return `<button type="button" class="vd-lane-lbl" data-vd-lane-strike="${l}" data-vd-strike-lane="${l}" title="${esc(laneTitle)}" ${laneStrikeDisabled}><span class="vd-lane-id">${vdPortalGateSvg()}<span>J${l}</span></span><span class="vd-lane-threat${alertCls}">${cnt > 0 ? `${cnt} musuh` : "Aman"}</span></button>`;
    }).join("");

    const conduits = Array.from({ length: gridLanes }, () => `<span class="vd-conduit-line" aria-hidden="true"></span>`).join("");

    return `
      <div class="vd-flow-bar">
        <div class="vd-flow-left">
          <span class="vd-flow-pill spawn">&#9660; Spawn (B3)</span>
          <span class="vd-flow-pill vault">&#9632; Brankas (B0)</span>
          ${phaseLabel ? `<span class="vd-phase-pill" id="vd-phase-pill">${esc(phaseLabel)}</span>` : ""}
        </div>
        <div class="vd-flow-right">
          <button type="button" class="vd-sfx-btn ${vdSoundEnabled ? "is-on" : ""}" id="btn-vd-sfx" aria-pressed="${vdSoundEnabled ? "true" : "false"}" title="Aktifkan/matikan efek suara Web Audio">${vdSoundEnabled ? "&#128266; SFX ON" : "&#128263; SFX OFF"}</button>
        </div>
      </div>
      <div class="vd-lane-head">${laneHeaders}</div>
      <div class="vd-grid">${cells.join("")}</div>
      <div class="vd-conduit-bridge" aria-hidden="true">${conduits}</div>
      <div class="vd-vault-wall ${vaultBarCls}${turnFx && turnFx.vaultFx ? ` ${turnFx.vaultFx}` : ""}">
        ${turnFx && turnFx.vaultSparks ? vdSparksHtml(turnFx.vaultSparks) : ""}
        ${turnFx && turnFx.vaultFloat ? `<span class="vd-fx-float is-${esc(turnFx.vaultFloat.kind)}" aria-hidden="true">${esc(turnFx.vaultFloat.text)}</span>` : ""}
        <div class="vd-vault-wall-left">
          ${vdVaultDoorSvg(vaultBarCls)}
          <div class="vd-vault-meta">
            <span class="vd-vault-title">Inti Brankas</span>
            <span class="vd-vault-sub">Pertahankan Baris 0 (HP &gt; 0)</span>
          </div>
        </div>
        <div class="vd-vault-hp-box">
          <span class="vd-vault-hp-val">HP ${esc(vaultHp)} / ${esc(maxVaultHp)}</span>
          <div class="vd-vault-bar"><div class="vd-vault-bar-fill ${vaultBarCls}" style="width:${vaultPct}%;"></div></div>
        </div>
      </div>`;
  };

  const stopTimer = () => {
    if (activeTimerId !== null) {
      clearInterval(activeTimerId);
      activeTimerId = null;
    }
  };

  const startCountdown = (deadlineIso) => {
    stopTimer();
    const el = document.getElementById("promo-timer");
    if (!el || !deadlineIso) return;
    const deadlineMs = Date.parse(deadlineIso);
    if (Number.isNaN(deadlineMs)) return;
    const tick = () => {
      const remainSec = Math.max(0, Math.ceil((deadlineMs - Date.now()) / 1000));
      const mm = String(Math.floor(remainSec / 60)).padStart(2, "0");
      const ss = String(remainSec % 60).padStart(2, "0");
      el.textContent = `Sisa waktu: ${mm}:${ss}`;
      el.classList.toggle("urgent", remainSec <= 15);
      if (remainSec <= 0) stopTimer();
    };
    tick();
    activeTimerId = setInterval(tick, 500);
  };

  const modeLabel = (mode, sub) => {
    if (mode === "advanced_quiz") return "Kuis Analisis Parametrik";
    if (mode === "vault_defense") return "Vault Defense (3×4)";
    if (mode === "rapid_validation") {
      return sub === "moving_target"
        ? "Rapid Validation · Target Bergerak"
        : (sub === "number_sequence" ? "Rapid Validation · Urutan Angka" : "Rapid Validation");
    }
    return String(mode || "-");
  };

  const renderPromotionCard = (s) => {
    const emp = s.employee;
    const promo = s.promotion;
    if (!emp || emp.status !== "PERMANENT" || !promo) return "";
    const pStatus = promo.promotion_status || "NONE";
    const stats = promo.stats || {};
    const rule = promo.rule;
    const tierCfg = (s.config && s.config.tiers) || {};
    const labelTier = (tid) => (tierCfg[tid] && tierCfg[tid].label) || tid || "-";
    const pExam = promo.promotion_exam;
    const cur = pExam && pExam.current_exam;

    let body = "";
    if (promo.manual_admin_only) {
      const lockMsg = promo.hrd_slot_locked
        ? "Slot HRD saat ini dikunci oleh Admin."
        : "Slot HRD terbuka — menunggu pertimbangan pengangkatan manual Admin.";
      body = `
        <div class="notice notice-warn">
          Promosi dari <strong>${esc(labelTier(emp.tier_id))}</strong> ke <strong>${esc(labelTier(promo.promotion_target_tier))}</strong>
          khusus pengangkatan manual Admin (jabatan simulasi, bukan hak akses Admin sistem). ${esc(lockMsg)}
        </div>`;
    } else if (!rule) {
      body = `<div class="notice notice-ok">Anda telah berada di jabatan <strong>${esc(labelTier(emp.tier_id))}</strong>.</div>`;
    } else {
      const reqExams = Number(rule.required_exams || 1);
      const progGrid = `
        <div class="grid" style="margin-bottom:12px;">
          <div class="kpi"><div class="kpi-lbl">Target Tier</div><div class="kpi-val">${esc(labelTier(rule.target_tier))}</div></div>
          <div class="kpi"><div class="kpi-lbl">Shift Selesai</div><div class="kpi-val">${esc(stats.total_shifts_completed || 0)} / ${esc(rule.min_shifts_completed || 0)}</div></div>
          <div class="kpi"><div class="kpi-lbl">Rata-Rata Akurasi</div><div class="kpi-val">${esc(stats.avg_accuracy_pct || 0)}% / ${esc(rule.min_avg_accuracy_pct || 0)}%</div></div>
          <div class="kpi"><div class="kpi-lbl">Ujian Wajib</div><div class="kpi-val">${esc(reqExams)} mode acak</div></div>
        </div>`;

      if (pStatus === "NONE") {
        body = progGrid + `<div class="notice">Selesaikan target shift dan akurasi di atas untuk membuka ujian promosi.</div>`;
      } else if (pStatus === "ELIGIBLE") {
        body = progGrid + `
          <div class="notice notice-ok">Anda memenuhi syarat promosi ke <strong>${esc(labelTier(promo.promotion_target_tier))}</strong>! Shift harian tetap dapat dikerjakan normal selama proses promosi.</div>
          <button type="button" class="btn btn-primary" id="btn-promo-start" ${s.freeze_open ? "" : "disabled"}>Mulai Ujian Promosi</button>`;
      } else if (pStatus === "COOLDOWN") {
        body = progGrid + `
          <div class="notice notice-bad">
            Masa cooldown ujian promosi aktif hingga <strong>${esc(promo.promotion_cooldown_until || "-")}</strong> (WIB). Anda tetap dapat bekerja shift harian seperti biasa.
          </div>`;
      } else if (pStatus === "PENDING_HRD_APPROVAL") {
        const doneList = ((pExam && pExam.completed_modes) || []).map((c) => `${modeLabel(c.mode, c.subvariant)} (${c.score || "OK"})`).join(", ");
        body = progGrid + `
          <div class="notice notice-ok">
            Seluruh ujian promosi (${esc(doneList || "lulus")}) telah diselesaikan! Menunggu persetujuan Admin/HRD. Shift harian tetap berjalan normal.
          </div>`;
      } else if (pStatus === "EXAM_IN_PROGRESS" && pExam) {
        const doneCount = (pExam.completed_modes || []).length;
        const headerMeta = `
          <div class="promo-head">
            <div class="brand-sub">Progres ujian: <strong>${esc(doneCount)} / ${esc(pExam.required_exams)}</strong> selesai${cur ? ` &bull; Mode: <strong>${esc(modeLabel(cur.mode, cur.subvariant))}</strong>` : ""}</div>
            ${cur && cur.deadline_at_wib ? `<span class="timer-pill" id="promo-timer">Sisa waktu: --:--</span>` : ""}
          </div>`;

        if (pExam.awaiting_next_exam || !cur) {
          body = progGrid + headerMeta + `
            <div class="notice notice-ok">Ujian tahap sebelumnya lulus! Lanjutkan ke ujian mode berikutnya.</div>
            <button type="button" class="btn btn-primary" id="btn-promo-start" ${s.freeze_open ? "" : "disabled"}>Mulai Ujian Berikutnya</button>`;
        } else if (cur.mode === "advanced_quiz") {
          body = progGrid + headerMeta +
            `<p class="brand-sub" style="margin-bottom:10px;">Lulus jika menjawab benar minimal <strong>${esc(cur.pass_min)} / ${esc(cur.total_questions)}</strong> soal sebelum waktu habis.</p>` +
            renderQuestions(cur.questions || [], "promo-quiz-form", "Kirim Jawaban Ujian");
        } else if (cur.mode === "vault_defense") {
          const nextVdKey = `${cur.exam_id || ""}:${cur.step_index ?? 0}`;
          if (nextVdKey !== vdStateKey) {
            vdStateKey = nextVdKey;
            vdQueue = [];
          }
          const turnFx = (vdPendingFx && vdPendingFx.key === nextVdKey) ? vdPendingFx : null;
          if (turnFx) vdPendingFx = null;
          const enemies = cur.active_enemies || [];
          const defenders = cur.defenders || [];
          const stageNum = Number(cur.stage || 1);
          const totalStages = Number(cur.total_stages || 1);
          const turnNum = Number(cur.turn || 1);
          const maxTurns = Number(cur.max_turns_per_stage || 20);
          const maxVaultHp = Number(cur.max_vault_hp || 10);
          const vaultHp = Number(cur.vault_hp || 0);
          const vaultPct = Math.max(0, Math.min(100, Math.round((vaultHp / Math.max(1, maxVaultHp)) * 100)));
          const vaultBarCls = vaultPct <= 30 ? "is-bad" : (vaultPct <= 60 ? "is-warn" : "");
          const gridRows = Number(cur.grid_rows || 4);
          const gridLanes = Number(cur.grid_lanes || 3);
          const maxAp = Number(cur.ap_per_turn || 2);
          const usedAp = vdQueue.reduce((sum, act) => sum + vdActionCost(act), 0);
          const remAp = Math.max(0, maxAp - usedAp);
          const hasQueuedRepair = vdQueue.some((act) => act.type === "repair");
          const canFreezeAct = Boolean(s.freeze_open);
          const selLane = Math.max(0, Math.min(gridLanes - 1, Number(vdDeployLane || 0)));
          const selRow = Math.max(0, Math.min(gridRows - 2, Number(vdDeployRow || 0)));
          const selUnit = vdDeployUnit === "barrier" ? "barrier" : "sentinel";
          const activeTool = (vdActiveTool === "sentinel" || vdActiveTool === "barrier") ? vdActiveTool : "strike";

          const boardInnerHtml = vdBuildBoardHtml(cur, {
            queue: vdQueue,
            activeTool,
            remAp,
            canFreezeAct,
            turnFx,
            phaseLabel: "",
            isPlayback: false,
          });

          const strikeBtns = Array.from({ length: gridLanes }, (_, l) => {
            const cnt = enemies.filter((e) => Number(e.lane) === l).length;
            const dis = !canFreezeAct || remAp < 1 ? "disabled" : "";
            const sub = cnt > 0 ? `${cnt} musuh · 3 DMG` : "Kosong";
            return `<button type="button" class="btn vd-strike-btn" data-vd-add='{"type":"strike","lane":${l}}' data-vd-strike-lane="${l}" ${dis}><span>Strike J${l}</span><small>${esc(sub)}</small></button>`;
          }).join("");

          const cellHasDef = defenders.some((d) => Number(d.lane) === selLane && Number(d.row) === selRow);
          const cellHasEnemy = enemies.some((e) => Number(e.lane) === selLane && Number(e.row) === selRow);
          const cellHasQueued = vdQueue.some((a) => a.type === "deploy" && Number(a.lane) === selLane && Number(a.row) === selRow);
          const laneHasQueuedStrike = vdQueue.some((a) => a.type === "strike" && Number(a.lane) === selLane);

          let deployReason = "";
          let deployBlocked = false;
          if (!canFreezeAct) {
            deployBlocked = true;
            deployReason = "Layanan sedang dibekukan sementara.";
          } else if (remAp < 1) {
            deployBlocked = true;
            deployReason = "AP giliran ini habis.";
          } else if (cellHasDef) {
            deployBlocked = true;
            deployReason = `Slot J${selLane}·B${selRow} sudah ditempati unit pertahanan.`;
          } else if (cellHasQueued) {
            deployBlocked = true;
            deployReason = `Slot J${selLane}·B${selRow} sudah ada di antrean Deploy.`;
          } else if (cellHasEnemy && !laneHasQueuedStrike) {
            deployBlocked = true;
            deployReason = `Slot J${selLane}·B${selRow} berisi musuh. Pilih slot lain atau Strike J${selLane} dulu.`;
          } else if (cellHasEnemy && laneHasQueuedStrike) {
            deployReason = `Pastikan Strike J${selLane} mengalahkan musuh di B${selRow} sebelum Deploy.`;
          } else {
            deployReason = `Siap pasang ${selUnit === "barrier" ? "Barrier (5 HP, Blokir)" : "Sentinel (2 HP, DMG 2)"} di J${selLane}·B${selRow}.`;
          }

          let repairReason = "+3 HP brankas (maks 10), hanya 1× per stage.";
          let repairDisabled = false;
          if (!canFreezeAct) {
            repairDisabled = true;
            repairReason = "Layanan sedang dibekukan sementara.";
          } else if (cur.repair_used_in_stage) {
            repairDisabled = true;
            repairReason = "Repair sudah dipakai pada stage ini.";
          } else if (hasQueuedRepair) {
            repairDisabled = true;
            repairReason = "Repair sudah ada di antrean giliran ini.";
          } else if (vaultHp >= maxVaultHp) {
            repairDisabled = true;
            repairReason = "HP Brankas sudah penuh (10/10).";
          } else if (remAp < 2) {
            repairDisabled = true;
            repairReason = `Butuh 2 AP (tersisa ${remAp} AP).`;
          }

          const apPips = Array.from({ length: maxAp }, (_, idx) =>
            `<span class="vd-ap-pip ${idx >= remAp ? "spent" : ""}" aria-hidden="true"></span>`
          ).join("");

          const qHtml = vdQueue.length
            ? vdQueue.map((a, idx) => {
                const txt = a.type === "strike" ? `Strike J${a.lane}`
                  : (a.type === "deploy" ? `${a.unit === "barrier" ? "Barrier" : "Sentinel"} J${a.lane}·B${a.row}`
                    : (a.type === "repair" ? "Repair +3 HP" : "Pass"));
                return `<button type="button" class="vd-q-chip" data-vd-rm="${idx}" title="Hapus dari antrean"><span class="vd-q-num">${idx + 1}</span><span>${esc(txt)}</span><span aria-hidden="true">&times;</span></button>`;
              }).join("")
            : `<span class="vd-tool-hint">Antrean kosong = Pass</span>`;

          const toolHint = !canFreezeAct
            ? "Layanan sedang dibekukan sementara."
            : (remAp < 1
              ? "AP habis — klik Eksekusi Giliran atau hapus chip antrean."
              : (activeTool === "strike"
                ? "Alat Strike aktif: klik gerbang atau koridor musuh untuk antre serangan (3 DMG)."
                : (activeTool === "sentinel"
                  ? "Alat Sentinel aktif: sorot & klik ubin kosong B0–B2 untuk pasang turret (HP 2 · DMG 2)."
                  : "Alat Barrier aktif: sorot & klik ubin kosong B0–B2 untuk pasang tameng (HP 5 · Blokir).")));

          const logItems = (cur.last_turn_log || []).map((line) => {
            const meta = vdLogMeta(line);
            return `<li class="vd-log-item ${meta.cls}"><span class="vd-log-tag">${esc(meta.tag)}</span><span>${esc(line)}</span></li>`;
          }).join("");

          const submitLabel = vdQueue.length ? `Eksekusi Giliran (${usedAp} AP)` : "Eksekusi Giliran (Pass)";

          body = headerMeta + `
            <div class="vd-kpi-grid">
              <div class="kpi">
                <div class="kpi-lbl">Stage / Giliran</div>
                <div class="kpi-val">${esc(stageNum)}/${esc(totalStages)} &bull; T${esc(turnNum)}/${esc(maxTurns)}</div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">HP Brankas</div>
                <div class="kpi-val">${esc(vaultHp)} / ${esc(maxVaultHp)}</div>
                <div class="vd-vault-bar"><div class="vd-vault-bar-fill ${vaultBarCls}" style="width:${vaultPct}%;"></div></div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">Gelombang Sisa</div>
                <div class="kpi-val">${esc(cur.remaining_waves_in_stage)} / 3</div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">AP Tersisa</div>
                <div class="kpi-val">${esc(remAp)} / ${esc(maxAp)} AP</div>
              </div>
            </div>

            <details class="vd-guide" id="vd-guide"${vdGuideOpen ? " open" : ""}>
              <summary>Cara Main Vault Defense (Aturan Asli)</summary>
              <div class="vd-guide-grid">
                <div class="vd-guide-item"><strong>Tujuan Menang:</strong> Bertahan hingga semua gelombang di <strong>${esc(totalStages)} stage</strong> habis dengan HP Brankas &gt; 0 (maks ${esc(maxTurns)} giliran/stage).</div>
                <div class="vd-guide-item"><strong>AP &amp; Giliran:</strong> Setiap giliran mendapat <strong>${esc(maxAp)} AP</strong> (tidak bisa ditabung). Antrean kosong berarti <strong>Pass</strong>.</div>
                <div class="vd-guide-item"><strong>Musuh:</strong> <em>Intruder</em> (DMG 1, HP ${esc(2 + Math.floor(stageNum / 2))} di Stage ${esc(stageNum)}) &amp; <em>Breaker</em> (DMG 2, muncul di gelombang 3 Stage &ge;2). Muncul di Baris 3 dan bergerak turun ke Baris 0 (Brankas).</div>
                <div class="vd-guide-item"><strong>Unit Deploy (1 AP, Baris 0–2):</strong> <em>Sentinel</em> (HP 2, DMG 2, otomatis menembak musuh terdekat di jalurnya &ge; barisnya) &amp; <em>Barrier</em> (HP 5, memblokir tanpa menyerang).</div>
                <div class="vd-guide-item"><strong>Strike (1 AP) &amp; Repair (2 AP):</strong> <em>Strike</em> memberi <strong>3 DMG</strong> ke musuh terdekat (baris terendah) di jalur itu. <em>Repair</em> memulihkan <strong>+3 HP</strong> Brankas (maks 10), maks 1&times;/stage.</div>
                <div class="vd-guide-item"><strong>Urutan Resolusi:</strong> Aksi pemain &rarr; Tembakan otomatis Sentinel &rarr; Gerak/serang musuh &rarr; Cek kekalahan &rarr; Gelombang baru / lanjut stage. Unit pertahanan &amp; kuota Repair direset tiap ganti stage.</div>
              </div>
            </details>

            <div class="vd-board-wrap" id="vd-board-wrap">${boardInnerHtml}</div>

            <div class="vd-tool-dock">
              <div class="vd-ap-bar ${remAp === 0 ? "is-empty" : ""}">
                <div class="vd-ap-left">
                  <span>AP tersisa: <strong>${esc(remAp)} / ${esc(maxAp)}</strong></span>
                  <span class="vd-ap-pips" aria-label="Indikator AP">${apPips}</span>
                </div>
                <div class="vd-queue" id="vd-queue">${qHtml}</div>
              </div>
              <div class="vd-palette-row">
                <div class="vd-tool-group" role="group" aria-label="Alat taktis Vault Defense">
                  <button type="button" class="vd-tool-btn is-strike${activeTool === "strike" ? " is-active" : ""}" data-vd-tool="strike" aria-pressed="${activeTool === "strike" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}>Strike <span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn is-sentinel${activeTool === "sentinel" ? " is-active" : ""}" data-vd-tool="sentinel" aria-pressed="${activeTool === "sentinel" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}>Sentinel <span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn${activeTool === "barrier" ? " is-active" : ""}" data-vd-tool="barrier" aria-pressed="${activeTool === "barrier" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}>Barrier <span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn" data-vd-add='{"type":"repair"}' ${repairDisabled ? "disabled" : ""} title="${esc(repairReason)}">Repair <span class="vd-cost-pill">2 AP</span></button>
                </div>
                <div class="vd-palette-exec">
                  <button type="button" class="btn" id="btn-vd-clear" ${vdQueue.length ? "" : "disabled"}>Reset</button>
                  <button type="button" class="btn btn-primary" id="btn-vd-submit" ${canFreezeAct ? "" : "disabled"}>${esc(submitLabel)}</button>
                </div>
              </div>
              <p class="vd-tool-hint">${esc(toolHint)}</p>
            </div>

            <details class="vd-adv-controls" id="vd-adv-controls"${vdAdvControlsOpen ? " open" : ""}>
              <summary>Kontrol Manual (Dropdown &amp; Jalur)</summary>
              <div class="vd-controls">
                <div class="vd-ctrl-group">
                  <div class="vd-ctrl-title"><span>Serang (Strike)</span><span class="vd-ctrl-cost">1 AP &middot; 3 DMG</span></div>
                  <div class="vd-strike-row">${strikeBtns}</div>
                  <p class="vd-hint">Menghantam musuh terdekat (baris terendah) pada jalur yang dipilih.</p>
                </div>

                <div class="vd-ctrl-group">
                  <div class="vd-ctrl-title"><span>Pasang Unit (Deploy)</span><span class="vd-ctrl-cost">1 AP &middot; B0–B2</span></div>
                  <div class="vd-deploy-fields">
                    <label class="fld">Unit
                      <select id="vd-unit">
                        <option value="sentinel"${selUnit === "sentinel" ? " selected" : ""}>Sentinel</option>
                        <option value="barrier"${selUnit === "barrier" ? " selected" : ""}>Barrier</option>
                      </select>
                    </label>
                    <label class="fld">Jalur
                      <select id="vd-lane">
                        <option value="0"${selLane === 0 ? " selected" : ""}>J0</option>
                        <option value="1"${selLane === 1 ? " selected" : ""}>J1</option>
                        <option value="2"${selLane === 2 ? " selected" : ""}>J2</option>
                      </select>
                    </label>
                    <label class="fld">Baris
                      <select id="vd-row">
                        <option value="0"${selRow === 0 ? " selected" : ""}>B0 (Brankas)</option>
                        <option value="1"${selRow === 1 ? " selected" : ""}>B1</option>
                        <option value="2"${selRow === 2 ? " selected" : ""}>B2</option>
                      </select>
                    </label>
                  </div>
                  <button type="button" class="btn" id="btn-vd-deploy" ${deployBlocked ? "disabled" : ""}>Tambah Deploy (1 AP)</button>
                  <p class="vd-hint ${deployBlocked && remAp >= 1 && canFreezeAct ? "warn" : ""}">${esc(deployReason)}</p>
                </div>

                <div class="vd-ctrl-group">
                  <div class="vd-ctrl-title"><span>Brankas (Repair)</span><span class="vd-ctrl-cost">2 AP &middot; +3 HP</span></div>
                  <button type="button" class="btn btn-ok" data-vd-add='{"type":"repair"}' ${repairDisabled ? "disabled" : ""}>Repair Brankas (2 AP)</button>
                  <p class="vd-hint ${repairDisabled && !cur.repair_used_in_stage && vaultHp < maxVaultHp ? "warn" : ""}">${esc(repairReason)}</p>
                </div>
              </div>
            </details>

            <div class="vd-log">
              <div class="vd-log-head">
                <strong>Log Giliran Terbaru</strong>
                <span class="badge badge-info">Stage ${esc(stageNum)} &middot; Giliran ${esc(turnNum)}</span>
              </div>
              <ul class="vd-log-list">${logItems}</ul>
            </div>` + progGrid;
        } else if (cur.mode === "rapid_validation" && cur.subvariant === "moving_target") {
          const gSize = Number(cur.grid_size || 4);
          const cellsHtml = (cur.cells || []).map((c) => {
            const cls = c.label === "TARGET" ? "rv-target" : (c.label === "Anomali" ? "rv-anomaly" : "");
            const txt = c.label === "KOSONG" ? "&middot;" : esc(c.label);
            return `<button type="button" class="rv-cell ${cls}" data-rv-row="${esc(c.row)}" data-rv-col="${esc(c.col)}" ${s.freeze_open ? "" : "disabled"}>${txt}</button>`;
          }).join("");
          body = progGrid + headerMeta + `
            <div class="notice notice-warn">Klik <strong>TARGET</strong> sebanyak <strong>${esc(cur.total_steps)}</strong> kali (target berpindah tiap klik benar). Hindari tombol <strong>Anomali</strong>!</div>
            <div class="brand-sub" style="margin-bottom:6px;">Langkah: <strong>${esc(cur.step_index)} / ${esc(cur.total_steps)}</strong> &bull; Miss: <strong>${esc(cur.misses)} / ${esc(cur.max_misses)}</strong></div>
            <div class="rv-grid" style="grid-template-columns:repeat(${gSize}, minmax(0, 1fr));">${cellsHtml}</div>`;
        } else if (cur.mode === "rapid_validation" && cur.subvariant === "number_sequence") {
          const cols = Number(cur.grid_cols || 4);
          const nextNum = Number(cur.step_index || 0) + 1;
          const cellsHtml = (cur.numbers || []).map((n, idx) => {
            const done = n < nextNum;
            return `<button type="button" class="rv-cell ${done ? "rv-done" : ""}" data-rv-idx="${idx}" ${done || !s.freeze_open ? "disabled" : ""}>${esc(n)}</button>`;
          }).join("");
          body = progGrid + headerMeta + `
            <div class="notice notice-warn">Klik angka berurutan dari <strong>1</strong> hingga <strong>${esc(cur.total_steps)}</strong> sebelum waktu habis!</div>
            <div class="brand-sub" style="margin-bottom:6px;">Target angka berikutnya: <strong>${esc(nextNum)}</strong> &bull; Selesai: <strong>${esc(cur.step_index)} / ${esc(cur.total_steps)}</strong></div>
            <div class="rv-grid" style="grid-template-columns:repeat(${cols}, minmax(0, 1fr));">${cellsHtml}</div>`;
        }
      }
    }

    return `
      <div class="card">
        <div class="promo-head">
          <h2 style="margin:0;">Promosi Tier ${statusBadge(pStatus)}</h2>
        </div>
        ${body}
      </div>`;
  };

  const renderWorker = (s) => {
    stopTimer();
    vdCancelPlayback();
    const emp = s.employee;
    const cfg = s.config || {};
    const cash = s.cash_status || {};
    const elig = s.shift_eligibility || {};
    const freezeNote = !s.freeze_open
      ? `<div class="notice notice-bad">${esc(s.freeze_message || "Layanan dibekukan sementara.")}</div>`
      : "";

    let mainHtml = "";
    if (!emp || emp.status === "RESIGNED" || emp.status === "TERMINATED" || (emp.status === "TEST_FAILED" && !s.cooldown_active)) {
      const note = emp && emp.status === "TEST_FAILED"
        ? `<div class="notice notice-warn">Masa cooldown tes masuk sudah selesai. Anda dapat melamar ulang hari ini.</div>`
        : (emp && emp.status === "TERMINATED"
          ? `<div class="notice notice-bad">Lamaran sebelumnya berstatus TERMINATED${emp.rejection_reason ? `: ${esc(emp.rejection_reason)}` : ""}.</div>`
          : "");
      const cards = (s.open_tiers || []).map((t) => `
        <div class="kpi">
          <div class="kpi-lbl">${esc(t.role_group === "hrd" ? "HRD" : "Reguler")}</div>
          <div class="kpi-val">${esc(t.label)}</div>
          <div class="brand-sub" style="margin:6px 0;">Gaji dasar: <strong>${rp(t.daily_salary_rp)}</strong> / shift</div>
          <div class="brand-sub" style="margin-bottom:10px;">Sisa kuota: <strong>${esc(t.quota_remaining)}</strong> / ${esc(t.quota_max)}</div>
          <button type="button" class="btn btn-primary" data-apply-tier="${esc(t.tier_id)}" ${t.quota_remaining <= 0 ? "disabled" : ""}>
            ${t.quota_remaining <= 0 ? "Kuota Penuh" : "Lamar Posisi Ini"}
          </button>
        </div>
      `).join("");
      mainHtml = `
        <div class="card">
          <h2>Lowongan Kantor Terbuka</h2>
          ${note}
          <div class="grid">${cards || '<p class="brand-sub">Belum ada lowongan terbuka.</p>'}</div>
        </div>`;
    } else if (emp.status === "APPLIED") {
      const qs = (emp.entrance_test && emp.entrance_test.questions) || [];
      mainHtml = `
        <div class="card">
          <h2>Tes Masuk Kantor (3 Soal) ${statusBadge(emp.status)}</h2>
          <p class="brand-sub" style="margin-bottom:12px;">Posisi dilamar: <strong>${esc(emp.applied_tier_id)}</strong>. Jawab benar minimal 2 dari 3 soal untuk lanjut ke peninjauan HRD.</p>
          ${renderQuestions(qs, "entrance-test-form", "Kirim Jawaban Tes Masuk")}
        </div>`;
    } else if (emp.status === "TEST_FAILED") {
      mainHtml = `
        <div class="card">
          <h2>Tes Masuk Belum Lulus ${statusBadge(emp.status)}</h2>
          <div class="notice notice-warn">
            Anda dapat melamar dan mengulang tes mulai <strong>${esc(emp.cooldown_until_wib || "besok")}</strong> (WIB).
          </div>
        </div>`;
    } else if (emp.status === "PENDING_HRD") {
      mainHtml = `
        <div class="card">
          <h2>Menunggu Persetujuan HRD ${statusBadge(emp.status)}</h2>
          <div class="notice notice-ok">
            Selamat, Anda lulus tes masuk! Lamaran untuk tier <strong>${esc(emp.applied_tier_id)}</strong> sedang menunggu persetujuan HRD/Admin.
          </div>
        </div>`;
    } else {
      const tierCfg = (cfg.tiers && cfg.tiers[emp.tier_id]) || {};
      const probReq = Number(cfg.probation_shifts_required || 3);
      const probDone = Number(emp.probation_shifts_done || 0);
      const shiftRows = (s.shifts || []).map((sh) => {
        const pe = sh.payroll_estimate || {};
        return `
          <tr>
            <td>${esc(sh.shift_date_wib)}</td>
            <td><code>${esc(sh.shift_id)}</code></td>
            <td>${statusBadge(sh.status)}</td>
            <td class="num">${sh.correct_count ?? "-"} / ${esc(sh.total_tasks || 3)}</td>
            <td class="num">${pe.gross_rp != null ? rp(pe.gross_rp) : "-"}</td>
            <td class="num">${pe.tax_rp != null ? rp(pe.tax_rp) : "-"}</td>
            <td class="num"><strong>${pe.net_rp != null ? rp(pe.net_rp) : "-"}</strong></td>
            <td>${pe.payout_status ? statusBadge(pe.payout_status) : "-"}</td>
          </tr>`;
      }).join("") || `<tr><td colspan="8" style="text-align:center;color:var(--muted);">Belum ada riwayat shift.</td></tr>`;

      const shiftBody = s.active_shift
        ? `<h3>Shift Hari Ini (${esc(s.active_shift.shift_date_wib)} WIB)</h3>
           ${renderQuestions(s.active_shift.tasks || [], "daily-shift-form", "Kirim Jawaban Shift")}`
        : `<div class="notice ${elig.can_start ? "notice-ok" : "notice-warn"}">${esc(elig.reason || "")}</div>
           <button type="button" class="btn btn-primary" id="btn-start-shift" ${elig.can_start ? "" : "disabled"}>
             Mulai Shift Harian
           </button>`;

      mainHtml = `
        <div class="card">
          <h2>Profil Karyawan ${statusBadge(emp.status)}</h2>
          <div class="grid">
            <div class="kpi"><div class="kpi-lbl">Jabatan / Tier</div><div class="kpi-val">${esc(tierCfg.label || emp.tier_id)}</div></div>
            <div class="kpi"><div class="kpi-lbl">Gaji Dasar / Shift</div><div class="kpi-val">${rp(emp.daily_salary_rp)}</div></div>
            <div class="kpi"><div class="kpi-lbl">Masa Percobaan</div><div class="kpi-val">${esc(probDone)} / ${esc(probReq)} shift</div></div>
            <div class="kpi"><div class="kpi-lbl">Sisa Kas Perusahaan</div><div class="kpi-val">${rp(cash.company_cash_rp)}</div></div>
          </div>
        </div>
        <div class="card">
          <h2>Shift Harian</h2>
          ${shiftBody}
        </div>
        ${renderPromotionCard(s)}
        <div class="card">
          <h2>Riwayat &amp; Slip Gaji</h2>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Tanggal WIB</th><th>Shift ID</th><th>Status</th>
                  <th class="num">Akurasi</th><th class="num">Bruto</th>
                  <th class="num">Pajak</th><th class="num">Bersih</th><th>Payout</th>
                </tr>
              </thead>
              <tbody>${shiftRows}</tbody>
            </table>
          </div>
        </div>`;
    }

    rootEl.innerHTML = freezeNote + mainHtml;

    rootEl.querySelectorAll("[data-apply-tier]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/apply", "POST", { tier_id: btn.dataset.applyTier });
          showToast(data.message || "Lamaran berhasil dikirim.", "ok");
          render(data.state);
        } catch (err) {
          showToast(err.message, "bad");
        }
      });
    });

    const etForm = document.getElementById("entrance-test-form");
    if (etForm && emp && emp.entrance_test) {
      etForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const answers = collectAnswers(etForm, emp.entrance_test.questions);
        if (!answers) { showToast("Pilih jawaban untuk ketiga soal terlebih dahulu.", "warn"); return; }
        try {
          const data = await api("/work/office/api/test/submit", "POST", { answers });
          showToast(data.message || "Tes masuk dikirim.", data.result && data.result.passed ? "ok" : "warn");
          render(data.state);
        } catch (err) {
          showToast(err.message, "bad");
        }
      });
    }

    const startBtn = document.getElementById("btn-start-shift");
    if (startBtn) {
      startBtn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/shift/start", "POST", {});
          showToast(data.message || "Shift harian dimulai.", "ok");
          render(data.state);
        } catch (err) {
          showToast(err.message, "bad");
        }
      });
    }

    const shForm = document.getElementById("daily-shift-form");
    if (shForm && s.active_shift) {
      shForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const answers = collectAnswers(shForm, s.active_shift.tasks);
        if (!answers) { showToast("Pilih jawaban untuk ketiga tugas shift terlebih dahulu.", "warn"); return; }
        try {
          const data = await api("/work/office/api/shift/submit", "POST", {
            shift_id: s.active_shift.shift_id,
            answers,
          });
          showToast(data.message || "Shift harian selesai.", "ok");
          render(data.state);
        } catch (err) {
          showToast(err.message, "bad");
        }
      });
    }

    const promo = s.promotion;
    const pExam = promo && promo.promotion_exam;
    const curExam = pExam && pExam.current_exam;
    if (curExam && curExam.deadline_at_wib) {
      startCountdown(curExam.deadline_at_wib);
    }

    const promoStartBtn = document.getElementById("btn-promo-start");
    if (promoStartBtn) {
      promoStartBtn.addEventListener("click", async () => {
        try {
          vdQueue = [];
          const data = await api("/work/office/api/promotion/exam/start", "POST", {});
          showToast(data.message || "Ujian promosi dimulai.", "ok");
          render(data.state);
        } catch (err) {
          showToast(err.message, "bad");
        }
      });
    }

    const promoQuizForm = document.getElementById("promo-quiz-form");
    if (promoQuizForm && curExam && curExam.mode === "advanced_quiz") {
      promoQuizForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const nonce = curExam.nonce;
        if (typeof nonce !== "string" || !nonce) {
          showToast("Sesi ujian tidak valid. Muat ulang halaman.", "warn");
          return;
        }
        const answers = collectAnswers(promoQuizForm, curExam.questions);
        if (!answers) { showToast("Jawab semua soal ujian terlebih dahulu.", "warn"); return; }
        try {
          const data = await api("/work/office/api/promotion/exam/quiz/submit", "POST", {
            answers,
            nonce,
          });
          showToast(data.message || "Jawaban ujian terkirim.", data.result && data.result.passed ? "ok" : "warn");
          render(data.state);
        } catch (err) {
          showToast(err.message, "bad");
          if (err.state) render(err.state);
        }
      });
    }

    if (curExam && curExam.mode === "vault_defense") {
      const maxAp = Number(curExam.ap_per_turn || 2);
      const getUsedAp = () => vdQueue.reduce((sum, act) => sum + vdActionCost(act), 0);

      const guideEl = document.getElementById("vd-guide");
      if (guideEl) {
        guideEl.addEventListener("toggle", () => {
          vdGuideOpen = guideEl.open;
        });
      }

      const advEl = document.getElementById("vd-adv-controls");
      if (advEl) {
        advEl.addEventListener("toggle", () => {
          vdAdvControlsOpen = advEl.open;
        });
      }

      const sfxBtn = document.getElementById("btn-vd-sfx");
      if (sfxBtn) {
        sfxBtn.addEventListener("click", () => {
          vdSoundEnabled = !vdSoundEnabled;
          try { localStorage.setItem("celeste_office_vd_sfx", vdSoundEnabled ? "1" : "0"); } catch (_) {}
          sfxBtn.classList.toggle("is-on", vdSoundEnabled);
          sfxBtn.setAttribute("aria-pressed", vdSoundEnabled ? "true" : "false");
          sfxBtn.innerHTML = vdSoundEnabled ? "&#128266; SFX ON" : "&#128263; SFX OFF";
          if (vdSoundEnabled) {
            vdGetAudioCtx();
            vdPlaySfx("ui");
          }
        });
      }

      rootEl.querySelectorAll("[data-vd-tool]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (vdPlaybackActive) return;
          const tool = btn.dataset.vdTool;
          if (tool === "strike" || tool === "sentinel" || tool === "barrier") {
            vdActiveTool = tool;
            if (tool === "sentinel" || tool === "barrier") vdDeployUnit = tool;
            vdPlaySfx("ui");
            render(s);
          }
        });
      });

      const unitSel = document.getElementById("vd-unit");
      const laneSel = document.getElementById("vd-lane");
      const rowSel = document.getElementById("vd-row");
      if (unitSel) {
        unitSel.addEventListener("change", () => {
          vdDeployUnit = unitSel.value === "barrier" ? "barrier" : "sentinel";
          vdActiveTool = vdDeployUnit;
          render(s);
        });
      }
      if (laneSel) {
        laneSel.addEventListener("change", () => {
          vdDeployLane = parseInt(laneSel.value, 10) || 0;
          render(s);
        });
      }
      if (rowSel) {
        rowSel.addEventListener("change", () => {
          vdDeployRow = parseInt(rowSel.value, 10) || 0;
          render(s);
        });
      }

      const pushStrike = (lane) => {
        if (!s.freeze_open || vdPlaybackActive) return;
        if (getUsedAp() + 1 > maxAp) {
          showToast(`AP tidak cukup (tersisa ${Math.max(0, maxAp - getUsedAp())} AP).`, "warn");
          return;
        }
        vdQueue.push({ type: "strike", lane });
        vdPlaySfx("ui");
        render(s);
      };

      const clearStrikePreview = () => {
        rootEl.querySelectorAll(".vd-strike-target").forEach((el) => el.classList.remove("vd-strike-target"));
        rootEl.querySelectorAll(".vd-strike-lane-active").forEach((el) => el.classList.remove("vd-strike-lane-active"));
      };

      const applyStrikePreview = (lane) => {
        clearStrikePreview();
        rootEl.querySelectorAll(`.vd-cell[data-vd-cell-lane="${lane}"]`).forEach((el) => {
          el.classList.add("vd-strike-lane-active");
        });
        const laneEnemies = (curExam.active_enemies || []).filter((e) => Number(e.lane) === lane);
        if (!laneEnemies.length) return;
        const nearestRow = Math.min(...laneEnemies.map((e) => Number(e.row)));
        const targetCell = rootEl.querySelector(`.vd-cell[data-vd-cell-lane="${lane}"][data-vd-cell-row="${nearestRow}"]`);
        if (targetCell) targetCell.classList.add("vd-strike-target");
      };

      const clearGhostPreview = () => {
        rootEl.querySelectorAll(".vd-hover-ghost").forEach((el) => el.remove());
        rootEl.querySelectorAll(".vd-sight-hover").forEach((el) => el.classList.remove("vd-sight-hover"));
      };

      const applyGhostPreview = (cell) => {
        clearGhostPreview();
        if (vdPlaybackActive) return;
        if (vdActiveTool !== "sentinel" && vdActiveTool !== "barrier") return;
        const lane = parseInt(cell.dataset.vdCellLane, 10);
        const row = parseInt(cell.dataset.vdCellRow, 10);
        if (Number.isNaN(lane) || Number.isNaN(row)) return;
        const ghost = document.createElement("div");
        ghost.className = "vd-hover-ghost";
        ghost.setAttribute("aria-hidden", "true");
        const label = vdActiveTool === "barrier" ? "Barrier" : "Sentinel";
        ghost.innerHTML = `${vdSpriteSvg(vdActiveTool)}<span>+ ${label}</span>`;
        cell.appendChild(ghost);
        if (vdActiveTool === "sentinel") {
          const candidates = (curExam.active_enemies || []).filter((e) => Number(e.lane) === lane && Number(e.row) >= row);
          if (candidates.length) {
            const tRow = Math.min(...candidates.map((e) => Number(e.row)));
            for (let r = row + 1; r <= tRow; r += 1) {
              const sc = rootEl.querySelector(`.vd-cell[data-vd-cell-lane="${lane}"][data-vd-cell-row="${r}"]`);
              if (sc) sc.classList.add("vd-sight-hover");
            }
          }
        }
      };

      const handleCellActivate = (cell) => {
        if (!s.freeze_open || vdPlaybackActive) return;
        const act = cell.dataset.vdCellAct;
        const lane = parseInt(cell.dataset.vdCellLane, 10);
        const row = parseInt(cell.dataset.vdCellRow, 10);
        if (!act || Number.isNaN(lane) || Number.isNaN(row)) return;
        if (act === "remove") {
          for (let idx = vdQueue.length - 1; idx >= 0; idx -= 1) {
            const a = vdQueue[idx];
            if (a.type === "deploy" && Number(a.lane) === lane && Number(a.row) === row) {
              vdQueue.splice(idx, 1);
              vdPlaySfx("ui");
              render(s);
              return;
            }
          }
          return;
        }
        if (act === "strike") {
          pushStrike(lane);
          return;
        }
        if (act === "deploy") {
          if (getUsedAp() + 1 > maxAp) {
            showToast(`AP tidak cukup (tersisa ${Math.max(0, maxAp - getUsedAp())} AP).`, "warn");
            return;
          }
          const chosenUnit = (vdActiveTool === "sentinel" || vdActiveTool === "barrier")
            ? vdActiveTool
            : (unitSel && unitSel.value === "barrier" ? "barrier" : "sentinel");
          vdDeployUnit = chosenUnit;
          vdDeployLane = lane;
          vdDeployRow = row;
          vdQueue.push({
            type: "deploy",
            unit: chosenUnit,
            lane,
            row,
          });
          vdPlaySfx("ui");
          render(s);
        }
      };

      rootEl.querySelectorAll(".vd-cell[data-vd-cell-act]").forEach((cell) => {
        cell.addEventListener("click", () => handleCellActivate(cell));
        cell.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            handleCellActivate(cell);
          }
        });
      });

      rootEl.querySelectorAll('.vd-cell[data-vd-cell-act="deploy"]').forEach((cell) => {
        cell.addEventListener("mouseenter", () => applyGhostPreview(cell));
        cell.addEventListener("focus", () => applyGhostPreview(cell));
        cell.addEventListener("mouseleave", clearGhostPreview);
        cell.addEventListener("blur", clearGhostPreview);
      });

      rootEl.querySelectorAll("[data-vd-lane-strike]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const lane = parseInt(btn.dataset.vdLaneStrike, 10);
          if (!Number.isNaN(lane)) pushStrike(lane);
        });
      });

      rootEl.querySelectorAll("[data-vd-strike-lane]").forEach((el) => {
        const lane = parseInt(el.dataset.vdStrikeLane, 10);
        if (Number.isNaN(lane)) return;
        el.addEventListener("mouseenter", () => applyStrikePreview(lane));
        el.addEventListener("focus", () => applyStrikePreview(lane));
        el.addEventListener("mouseleave", clearStrikePreview);
        el.addEventListener("blur", clearStrikePreview);
      });

      rootEl.querySelectorAll("[data-vd-add]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (vdPlaybackActive) return;
          try {
            const act = JSON.parse(btn.dataset.vdAdd);
            const cost = vdActionCost(act);
            if (act.type === "repair" && (curExam.repair_used_in_stage || vdQueue.some((a) => a.type === "repair"))) {
              showToast("Repair hanya dapat dipakai 1x per stage.", "warn");
              return;
            }
            if (getUsedAp() + cost > maxAp) {
              showToast(`AP tidak cukup (tersisa ${Math.max(0, maxAp - getUsedAp())} AP).`, "warn");
              return;
            }
            vdQueue.push(act);
            vdPlaySfx("ui");
            render(s);
          } catch (_) {}
        });
      });
      const deployBtn = document.getElementById("btn-vd-deploy");
      if (deployBtn) {
        deployBtn.addEventListener("click", () => {
          if (vdPlaybackActive) return;
          if (getUsedAp() + 1 > maxAp) {
            showToast(`AP tidak cukup (tersisa ${Math.max(0, maxAp - getUsedAp())} AP).`, "warn");
            return;
          }
          vdDeployUnit = (document.getElementById("vd-unit").value === "barrier") ? "barrier" : "sentinel";
          vdDeployLane = parseInt(document.getElementById("vd-lane").value, 10) || 0;
          vdDeployRow = parseInt(document.getElementById("vd-row").value, 10) || 0;
          vdQueue.push({
            type: "deploy",
            unit: vdDeployUnit,
            lane: vdDeployLane,
            row: vdDeployRow,
          });
          vdPlaySfx("ui");
          render(s);
        });
      }
      const clearBtn = document.getElementById("btn-vd-clear");
      if (clearBtn) {
        clearBtn.addEventListener("click", () => {
          if (vdPlaybackActive) return;
          vdQueue = [];
          vdPlaySfx("ui");
          render(s);
        });
      }
      rootEl.querySelectorAll("[data-vd-rm]").forEach((btn) => {
        btn.addEventListener("click", () => {
          if (vdPlaybackActive) return;
          const idx = parseInt(btn.dataset.vdRm, 10);
          vdQueue.splice(idx, 1);
          vdPlaySfx("ui");
          render(s);
        });
      });
      const submitVdBtn = document.getElementById("btn-vd-submit");
      if (submitVdBtn) {
        submitVdBtn.addEventListener("click", async () => {
          if (vdPlaybackActive) return;
          submitVdBtn.disabled = true;
          const actions = vdQueue.length ? vdQueue.slice() : [{ type: "pass" }];
          const prevSnap = {
            exam_id: curExam.exam_id,
            stage: curExam.stage,
            grid_lanes: curExam.grid_lanes,
            grid_rows: curExam.grid_rows,
            vault_hp: curExam.vault_hp,
            max_vault_hp: curExam.max_vault_hp,
            enemies: (curExam.active_enemies || []).map((e) => ({ ...e })),
            defenders: (curExam.defenders || []).map((d) => ({ ...d })),
          };
          try {
            const data = await api("/work/office/api/promotion/exam/vault/turn", "POST", {
              actions,
              step_index: curExam.step_index,
              nonce: curExam.nonce,
            });
            vdQueue = [];
            const nextPromo = data.state && data.state.promotion;
            const nextExam = nextPromo && nextPromo.promotion_exam && nextPromo.promotion_exam.current_exam;
            const sameExam = nextExam && nextExam.mode === "vault_defense" && nextExam.exam_id === prevSnap.exam_id;
            const { phases, finalFx, spawnedAny, stageCleared } = vdBuildTurnPhases(
              prevSnap,
              sameExam ? nextExam : null,
              actions,
              data.result || null
            );
            const boardEl = document.getElementById("vd-board-wrap");

            if (!boardEl || vdPrefersReducedMotion() || phases.length === 0) {
              if (stageCleared) vdPlaySfx("stage_clear");
              else if (spawnedAny) vdPlaySfx("spawn");
              if (sameExam) vdPendingFx = finalFx;
              showToast(data.message || "Giliran diproses.", data.result && data.result.exam_passed === false ? "warn" : "ok");
              render(data.state);
              return;
            }

            vdCancelPlayback();
            vdPlaybackActive = true;
            rootEl.querySelectorAll("[data-vd-tool], [data-vd-add], #btn-vd-clear, #btn-vd-deploy").forEach((el) => {
              el.disabled = true;
            });

            let offsetMs = 0;
            phases.forEach((ph) => {
              const tId = setTimeout(() => {
                const liveBoard = document.getElementById("vd-board-wrap");
                if (!liveBoard) return;
                liveBoard.innerHTML = vdBuildBoardHtml(ph.snap, {
                  queue: [],
                  activeTool: vdActiveTool,
                  remAp: 0,
                  canFreezeAct: false,
                  turnFx: ph.fx,
                  phaseLabel: ph.label,
                  isPlayback: true,
                });
                (ph.sfx || []).forEach((kind) => vdPlaySfx(kind));
              }, offsetMs);
              vdPlaybackTimers.push(tId);
              offsetMs += ph.dur;
            });

            const finalTimer = setTimeout(() => {
              vdCancelPlayback();
              if (stageCleared) vdPlaySfx("stage_clear");
              else if (spawnedAny) vdPlaySfx("spawn");
              if (sameExam) vdPendingFx = finalFx;
              showToast(data.message || "Giliran diproses.", data.result && data.result.exam_passed === false ? "warn" : "ok");
              render(data.state);
            }, offsetMs + 40);
            vdPlaybackTimers.push(finalTimer);
          } catch (err) {
            vdCancelPlayback();
            submitVdBtn.disabled = false;
            showToast(err.message, "bad");
            if (err.state) render(err.state);
          }
        });
      }
      if (vdFxTimerId !== null) {
        clearTimeout(vdFxTimerId);
        vdFxTimerId = null;
      }
      const hasActiveFx = rootEl.querySelector(".vd-fx-float, .vd-fx-beam, .vd-fx-sparks, .vd-fx-hit, .vd-fx-hitstop, .vd-fx-spawn, .vd-fx-deploy, .vd-fx-recoil, .vd-fx-advance, .vd-fx-lunge, .vd-fx-vault-heal, .vd-fx-vault-dmg");
      if (hasActiveFx) {
        vdFxTimerId = setTimeout(() => {
          rootEl.querySelectorAll(".vd-fx-float, .vd-fx-beam, .vd-fx-sparks").forEach((el) => el.remove());
          rootEl.querySelectorAll(".vd-fx-hit, .vd-fx-hitstop, .vd-fx-spawn, .vd-fx-deploy, .vd-fx-recoil, .vd-fx-advance, .vd-fx-lunge, .vd-fx-vault-heal, .vd-fx-vault-dmg").forEach((el) => {
            el.classList.remove("vd-fx-hit", "vd-fx-hitstop", "vd-fx-spawn", "vd-fx-deploy", "vd-fx-recoil", "vd-fx-advance", "vd-fx-lunge", "vd-fx-vault-heal", "vd-fx-vault-dmg");
          });
          vdFxTimerId = null;
        }, 620);
      }
    }

    if (curExam && curExam.mode === "rapid_validation") {
      rootEl.querySelectorAll("[data-rv-row]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (rapidInFlight) return;
          rapidInFlight = true;
          try {
            const data = await api("/work/office/api/promotion/exam/rapid/action", "POST", {
              step_index: curExam.step_index,
              nonce: curExam.nonce,
              row: parseInt(btn.dataset.rvRow, 10),
              col: parseInt(btn.dataset.rvCol, 10),
            });
            showToast(data.message || "", data.result && data.result.exam_passed === false ? "warn" : "ok");
            render(data.state);
          } catch (err) {
            showToast(err.message, "bad");
            if (err.state) render(err.state);
          } finally {
            rapidInFlight = false;
          }
        });
      });
      rootEl.querySelectorAll("[data-rv-idx]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          if (rapidInFlight) return;
          rapidInFlight = true;
          try {
            const data = await api("/work/office/api/promotion/exam/rapid/action", "POST", {
              step_index: curExam.step_index,
              nonce: curExam.nonce,
              cell_index: parseInt(btn.dataset.rvIdx, 10),
            });
            showToast(data.message || "", data.result && data.result.exam_passed === false ? "warn" : "ok");
            render(data.state);
          } catch (err) {
            showToast(err.message, "bad");
            if (err.state) render(err.state);
          } finally {
            rapidInFlight = false;
          }
        });
      });
    }
  };

  const renderAdmin = (s) => {
    stopTimer();
    const cfg = s.config || {};
    const cash = s.cash_status || {};
    const quota = s.quota || {};
    const qReg = quota.regular || { used: 0, max: 0, remaining: 0 };
    const qHrd = quota.hrd || { used: 0, max: 0, remaining: 0 };
    const hrdLocked = cfg.hrd_slot_locked !== false;
    const debugEnabled = s.debug_mode_enabled === true;
    const freezeNote = !s.freeze_open
      ? `<div class="notice notice-bad">${esc(s.freeze_message || "Layanan dibekukan sementara.")}</div>`
      : "";

    const pendingRows = (s.pending_applicants || []).map((p) => `
      <tr>
        <td><strong>${esc(p.worker_id)}</strong></td>
        <td>${esc(p.applied_tier_id)}</td>
        <td>${esc(p.entrance_test ? `${p.entrance_test.correct_count}/${p.entrance_test.total_questions}` : "-")}</td>
        <td>${esc(p.applied_at_wib || "-")}</td>
        <td>
          <div class="row-actions">
            <button type="button" class="btn btn-ok" data-approve="${esc(p.worker_id)}" data-tier="${esc(p.applied_tier_id)}">Setujui</button>
            <input type="text" placeholder="Alasan tolak" data-reject-reason="${esc(p.worker_id)}" style="width:150px;" />
            <button type="button" class="btn btn-danger" data-reject="${esc(p.worker_id)}">Tolak</button>
          </div>
        </td>
      </tr>`).join("") || `<tr><td colspan="5" style="text-align:center;color:var(--muted);">Tidak ada pelamar menunggu persetujuan.</td></tr>`;

    const pendingPromoRows = (s.pending_promotions || []).map((p) => {
      const done = ((p.promotion_exam && p.promotion_exam.completed_modes) || [])
        .map((c) => `${modeLabel(c.mode, c.subvariant)} (${c.score || "OK"})`)
        .join(", ");
      return `
        <tr>
          <td><strong>${esc(p.worker_id)}</strong></td>
          <td>${esc(p.tier_id)} &rarr; <strong>${esc(p.promotion_target_tier)}</strong></td>
          <td>${esc(done || "-")}</td>
          <td>
            <div class="row-actions">
              <button type="button" class="btn btn-ok" data-promo-approve="${esc(p.worker_id)}">Setujui Promosi</button>
              <input type="text" placeholder="Alasan tolak" data-promo-reject-reason="${esc(p.worker_id)}" style="width:150px;" />
              <button type="button" class="btn btn-danger" data-promo-reject="${esc(p.worker_id)}">Tolak Promosi</button>
            </div>
          </td>
        </tr>`;
    }).join("") || `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Tidak ada antrean persetujuan promosi.</td></tr>`;

    const empRows = (s.employees || []).map((e) => {
      const hrdBtns = [];
      if (e.status === "PERMANENT" && e.tier_id === "senior_3") {
        const dis = hrdLocked || Number(qHrd.remaining || 0) <= 0 ? "disabled" : "";
        hrdBtns.push(`<button type="button" class="btn btn-ok" data-hrd-appoint="${esc(e.worker_id)}" ${dis}>Angkat ke HRD</button>`);
      }
      if (e.status === "PERMANENT" && e.tier_id === "hrd") {
        const dis = Number(qReg.remaining || 0) <= 0 ? "disabled" : "";
        hrdBtns.push(`<button type="button" class="btn" data-hrd-demote="${esc(e.worker_id)}" ${dis}>Turunkan ke Senior 3</button>`);
      }
      return `
        <tr>
          <td><strong>${esc(e.worker_id)}</strong></td>
          <td>${statusBadge(e.status)} ${e.promotion_status && e.promotion_status !== "NONE" ? statusBadge(e.promotion_status) : ""}</td>
          <td>${esc(e.tier_id || e.applied_tier_id)}</td>
          <td class="num">${e.daily_salary_rp != null ? rp(e.daily_salary_rp) : "-"}</td>
          <td class="num">${esc(e.probation_shifts_done || 0)} / ${esc(cfg.probation_shifts_required || 3)}</td>
          <td><div class="row-actions">${hrdBtns.join("")}<button type="button" class="btn btn-danger" data-remove="${esc(e.worker_id)}">Hapus / Keluarkan</button></div></td>
        </tr>`;
    }).join("") || `<tr><td colspan="6" style="text-align:center;color:var(--muted);">Belum ada data karyawan.</td></tr>`;

    const shiftRows = (s.shifts || []).map((sh) => {
      const pe = sh.payroll_estimate || {};
      const canPay = sh.status === "COMPLETED" && pe.payout_status !== "PAID" && pe.payout_status !== "DEBUG_SKIPPED";
      return `
        <tr>
          <td>${esc(sh.shift_date_wib)}</td>
          <td>${esc(sh.worker_id)}</td>
          <td><code>${esc(sh.shift_id)}</code></td>
          <td class="num">${pe.gross_rp != null ? rp(pe.gross_rp) : "-"}</td>
          <td class="num">${pe.tax_rp != null ? rp(pe.tax_rp) : "-"}</td>
          <td class="num">${pe.net_rp != null ? rp(pe.net_rp) : "-"}</td>
          <td>${pe.payout_status ? statusBadge(pe.payout_status) : statusBadge(sh.status)}</td>
          <td>${canPay ? `<button type="button" class="btn btn-ok" data-pay-shift="${esc(sh.shift_id)}" ${s.freeze_open ? "" : "disabled"}>Bayar</button>` : "-"}</td>
        </tr>`;
    }).join("") || `<tr><td colspan="8" style="text-align:center;color:var(--muted);">Belum ada shift tercatat.</td></tr>`;

    const tierInputs = Object.entries(cfg.tiers || {}).map(([tid, tcfg]) => `
      <label class="fld">${esc(tcfg.label)} (${rp(tcfg.min_salary_rp)}–${rp(tcfg.max_salary_rp)})
        <input type="number" data-tier-salary="${esc(tid)}" value="${esc(tcfg.daily_salary_rp)}" min="${esc(tcfg.min_salary_rp)}" max="${esc(tcfg.max_salary_rp)}" />
      </label>`).join("");

    rootEl.innerHTML = freezeNote + `
      <div class="card">
        <h2>Ringkasan Anggaran &amp; Kuota (${esc(cash.month_wib || s.today_wib)})</h2>
        <div class="grid">
          <div class="kpi"><div class="kpi-lbl">Kas Perusahaan (company_cash)</div><div class="kpi-val">${rp(cash.company_cash_rp)}</div></div>
          <div class="kpi"><div class="kpi-lbl">Akun Kontra (issuance_account)</div><div class="kpi-val">${rp(cash.issuance_account_rp)}</div></div>
          <div class="kpi"><div class="kpi-lbl">Batas Kas Bulan Berjalan</div><div class="kpi-val">${rp(cash.cap_rp)}</div></div>
          <div class="kpi"><div class="kpi-lbl">Kuota Reguler / HRD</div><div class="kpi-val">${esc(qReg.used)}/${esc(qReg.max)} &bull; ${esc(qHrd.used)}/${esc(qHrd.max)}</div></div>
        </div>
        <div class="row-actions" style="margin-top:12px;">
          <button type="button" class="btn btn-primary" id="btn-topup-cash" ${s.freeze_open ? "" : "disabled"}>Top-Up Kas Bulanan ke Batas</button>
          <button type="button" class="btn ${hrdLocked ? "btn-ok" : "btn-danger"}" id="btn-toggle-hrd-lock" data-next-locked="${hrdLocked ? "false" : "true"}">
            ${hrdLocked ? "Buka Kunci Slot HRD" : "Kunci Slot HRD"}
          </button>
          <span class="badge ${hrdLocked ? "badge-bad" : "badge-ok"}">Slot HRD: ${hrdLocked ? "TERKUNCI" : "TERBUKA"}</span>
          <span id="admin-dbg-toggle-slot"></span>
          <span class="brand-sub">Kekurangan kas: <strong>${rp(cash.shortfall_rp)}</strong></span>
        </div>
      </div>
      ${debugEnabled ? '<div id="admin-debug-slot"></div>' : ""}
      <div class="card">
        <h2>Antrean Persetujuan Promosi (PENDING_HRD_APPROVAL)</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Worker</th><th>Perubahan Tier</th><th>Hasil Ujian</th><th>Aksi</th></tr></thead>
            <tbody>${pendingPromoRows}</tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <h2>Pelamar Menunggu Persetujuan (PENDING_HRD)</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Worker</th><th>Tier</th><th>Skor Tes</th><th>Waktu Lamar</th><th>Aksi</th></tr></thead>
            <tbody>${pendingRows}</tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <h2>Daftar Karyawan &amp; Pelamar</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Worker</th><th>Status</th><th>Tier</th><th class="num">Gaji / Shift</th><th class="num">Percobaan</th><th>Aksi</th></tr></thead>
            <tbody>${empRows}</tbody>
          </table>
        </div>
      </div>
      <div class="card">
        <h2>Konfigurasi Kantor &amp; Payroll</h2>
        <form id="admin-config-form">
          <div class="grid">
            <label class="fld">Kuota Reguler Maks<input type="number" id="cfg-max-reg" value="${esc(cfg.max_regular_quota)}" min="0" /></label>
            <label class="fld">Kuota HRD Maks<input type="number" id="cfg-max-hrd" value="${esc(cfg.max_hrd_quota)}" min="0" /></label>
            <label class="fld">Mode Periode Bayar
              <select id="cfg-pay-mode">
                ${["daily", "weekly", "monthly"].map((m) => `<option value="${m}" ${cfg.pay_period_mode === m ? "selected" : ""}>${m}</option>`).join("")}
              </select>
            </label>
            <label class="fld">Pajak Payroll (%)<input type="number" id="cfg-tax-pct" value="${esc(cfg.payroll_tax_pct)}" min="0" max="50" /></label>
            <label class="fld">Cooldown Promosi (hari WIB)<input type="number" id="cfg-promo-cd" value="${esc(cfg.promotion_cooldown_days ?? 2)}" min="1" max="30" /></label>
          </div>
          <h3>Nominal Gaji Harian per Tier (Rp)</h3>
          <div class="grid">${tierInputs}</div>
          <div style="margin-top:12px;"><button type="submit" class="btn btn-primary">Simpan Konfigurasi</button></div>
        </form>
      </div>
      <div class="card">
        <h2>Riwayat Shift &amp; Payroll</h2>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Tanggal</th><th>Worker</th><th>Shift ID</th><th class="num">Bruto</th><th class="num">Pajak</th><th class="num">Bersih</th><th>Status</th><th>Aksi</th></tr></thead>
            <tbody>${shiftRows}</tbody>
          </table>
        </div>
      </div>`;

    const topupBtn = document.getElementById("btn-topup-cash");
    if (topupBtn) {
      topupBtn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/cash/topup", "POST", {});
          showToast(data.message || "Top-up kas berhasil.", "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    }

    const hrdLockBtn = document.getElementById("btn-toggle-hrd-lock");
    if (hrdLockBtn) {
      hrdLockBtn.addEventListener("click", async () => {
        const nextLocked = hrdLockBtn.dataset.nextLocked === "true";
        try {
          const data = await api("/work/office/api/admin/hrd-slot/lock", "POST", { locked: nextLocked });
          showToast(data.message || "Status kunci slot HRD diperbarui.", nextLocked ? "warn" : "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    }

    if (typeof window.__mountOfficeDebugToggle === "function") {
      window.__mountOfficeDebugToggle(s, { api, showToast });
    }

    if (debugEnabled && typeof window.__mountOfficeDebugPanel === "function") {
      window.__mountOfficeDebugPanel(s, { api, esc, showToast, render });
    }

    rootEl.querySelectorAll("[data-promo-approve]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/promotions/approve", "POST", {
            worker_id: btn.dataset.promoApprove,
          });
          showToast(data.message || "Promosi disetujui.", "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-promo-reject]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const wid = btn.dataset.promoReject;
        const rInput = rootEl.querySelector(`[data-promo-reject-reason="${CSS.escape(wid)}"]`);
        const reason = (rInput && rInput.value.trim()) || "Ditolak oleh HRD";
        try {
          const data = await api("/work/office/api/admin/promotions/reject", "POST", {
            worker_id: wid,
            reason,
          });
          showToast(data.message || "Promosi ditolak.", "warn");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-hrd-appoint]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/hrd/appoint", "POST", {
            worker_id: btn.dataset.hrdAppoint,
          });
          showToast(data.message || "Karyawan diangkat menjadi HRD.", "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-hrd-demote]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/hrd/demote", "POST", {
            worker_id: btn.dataset.hrdDemote,
          });
          showToast(data.message || "Karyawan diturunkan ke Senior 3.", "warn");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-approve]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/applications/approve", "POST", {
            worker_id: btn.dataset.approve,
            tier_id: btn.dataset.tier,
          });
          showToast(data.message || "Lamaran disetujui.", "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-reject]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const wid = btn.dataset.reject;
        const rInput = rootEl.querySelector(`[data-reject-reason="${CSS.escape(wid)}"]`);
        const reason = (rInput && rInput.value.trim()) || "Ditolak oleh HRD";
        try {
          const data = await api("/work/office/api/admin/applications/reject", "POST", {
            worker_id: wid,
            reason,
          });
          showToast(data.message || "Lamaran ditolak.", "warn");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-remove]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/employees/remove", "POST", {
            worker_id: btn.dataset.remove,
          });
          showToast(data.message || "Data karyawan dihapus.", "warn");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    rootEl.querySelectorAll("[data-pay-shift]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const data = await api("/work/office/api/admin/payroll/pay", "POST", {
            shift_id: btn.dataset.payShift,
          });
          showToast(data.message || "Payroll shift dibayarkan.", "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    });

    const cfgForm = document.getElementById("admin-config-form");
    if (cfgForm) {
      cfgForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const tiers = {};
        cfgForm.querySelectorAll("[data-tier-salary]").forEach((inp) => {
          tiers[inp.dataset.tierSalary] = parseInt(inp.value, 10);
        });
        try {
          const data = await api("/work/office/api/admin/config", "POST", {
            max_regular_quota: parseInt(document.getElementById("cfg-max-reg").value, 10),
            max_hrd_quota: parseInt(document.getElementById("cfg-max-hrd").value, 10),
            pay_period_mode: document.getElementById("cfg-pay-mode").value,
            payroll_tax_pct: parseInt(document.getElementById("cfg-tax-pct").value, 10),
            promotion_cooldown_days: parseInt(document.getElementById("cfg-promo-cd").value, 10),
            tiers,
          });
          showToast(data.message || "Konfigurasi disimpan.", "ok");
          render(data.state);
        } catch (err) { showToast(err.message, "bad"); }
      });
    }
  };

  const render = (s) => {
    if (!s) return;
    if (s.mode === "admin") renderAdmin(s);
    else renderWorker(s);
  };

  render(boot.state);
})();
"""


_OFFICE_DEBUG_TOGGLE_JS = r"""
(() => {
  window.__mountOfficeDebugToggle = (s, ctx) => {
    const slot = document.getElementById("admin-dbg-toggle-slot");
    if (!slot) return;
    const { api, showToast } = ctx;
    const on = s.debug_mode_enabled === true;
    slot.innerHTML = `<button type="button" class="btn ${on ? "btn-danger" : "btn-ok"}" id="btn-toggle-debug-mode" data-next-debug="${on ? "false" : "true"}">${on ? "Mode Testing: ON" : "Mode Testing: OFF"}</button>`;
    const btn = document.getElementById("btn-toggle-debug-mode");
    if (btn) {
      btn.addEventListener("click", async () => {
        const nextEnabled = btn.dataset.nextDebug === "true";
        try {
          await api("/work/office/api/admin/debug/toggle", "POST", { enabled: nextEnabled });
          window.location.reload();
        } catch (err) { showToast(err.message, "bad"); }
      });
    }
  };
})();
"""


_OFFICE_DEBUG_ADMIN_JS = r"""
(() => {
  let selectedWorker = "";
  let customWorker = "";
  let customFormOpen = false;
  let lastFeedback = null;
  let selectedForceKey = "advanced_quiz";

  window.__mountOfficeDebugPanel = (s, ctx) => {
    const slot = document.getElementById("admin-debug-slot");
    if (!slot) return;
    const { api, esc, showToast, render } = ctx;
    const employees = s.employees || [];
    const summaries = s.worker_summaries || {};

    if (selectedWorker && !employees.some((e) => e.worker_id === selectedWorker)) {
      selectedWorker = "";
    }

    const empOpts = employees.map((e) => {
      const wid = String(e.worker_id || "");
      const sel = wid === selectedWorker ? " selected" : "";
      return `<option value="${esc(wid)}"${sel}>${esc(wid)} (${esc(e.status)} / ${esc(e.tier_id || e.applied_tier_id)})</option>`;
    }).join("");
    const tiers = ["junior_1", "junior_2", "junior_3", "senior_1", "senior_2", "senior_3"];
    const tierOpts = tiers.map((t) => `<option value="${esc(t)}">${esc(t)}</option>`).join("");

    const badgeFor = (st) => {
      const v = String(st || "");
      if (v === "PERMANENT" || v === "PAID" || v === "ELIGIBLE") return `<span class="badge badge-ok">${esc(v)}</span>`;
      if (v === "PROBATION" || v === "PENDING_HRD" || v === "IN_PROGRESS" || v === "PENDING_HRD_APPROVAL") {
        return `<span class="badge badge-warn">${esc(v)}</span>`;
      }
      if (v === "EXAM_IN_PROGRESS" || v === "DEBUG_SKIPPED") return `<span class="badge badge-info">${esc(v)}</span>`;
      if (v === "TEST_FAILED" || v === "TERMINATED" || v === "RESIGNED" || v === "COOLDOWN") {
        return `<span class="badge badge-bad">${esc(v)}</span>`;
      }
      return `<span class="badge">${esc(v || "NONE")}</span>`;
    };

    const renderSummaryStrip = (wid) => {
      if (!wid) {
        return `<span style="color:var(--muted);">Pilih atau ketik <code>worker_id</code> untuk melihat ringkasan status live.</span>`;
      }
      const sum = summaries[wid];
      if (!sum) {
        return `<span style="color:var(--muted);">Target baru: <strong>${esc(wid)}</strong> (belum terdaftar di <code>work_office.json</code> — akan dibuat saat preset/custom state diterapkan).</span>`;
      }
      let todayHtml = `<span class="badge">Belum ada</span>`;
      if (sum.has_shift_today_wib) {
        const pay = sum.today_shift_payout_status ? ` · ${badgeFor(sum.today_shift_payout_status)}` : "";
        todayHtml = `${badgeFor(sum.today_shift_status)}${pay}`;
      }
      return `
        <span class="dbg-stat"><span class="dbg-stat-lbl">Status</span> ${badgeFor(sum.status)}</span>
        <span class="dbg-stat"><span class="dbg-stat-lbl">Tier</span> <strong>${esc(sum.tier || "-")}</strong></span>
        <span class="dbg-stat"><span class="dbg-stat-lbl">Shift</span> <strong>${esc(sum.completed_shifts ?? 0)}</strong></span>
        <span class="dbg-stat"><span class="dbg-stat-lbl">Promosi</span> ${badgeFor(sum.promotion_status || "NONE")}</span>
        <span class="dbg-stat"><span class="dbg-stat-lbl">Hari Ini (WIB)</span> ${todayHtml}</span>`;
    };

    const activeTarget = () => (customWorker.trim() || selectedWorker.trim());
    const feedbackHtml = lastFeedback
      ? `<div class="notice ${lastFeedback.kind === "bad" ? "notice-bad" : (lastFeedback.kind === "warn" ? "notice-warn" : "notice-ok")}">${esc(lastFeedback.msg)}</div>`
      : "";

    const forceOptions = [
      { key: "advanced_quiz", label: "advanced_quiz" },
      { key: "vault_defense", label: "vault_defense" },
      { key: "rapid_validation:moving_target", label: "rapid_validation · moving_target" },
      { key: "rapid_validation:number_sequence", label: "rapid_validation · number_sequence" },
    ];
    const forceOptHtml = forceOptions.map((o) =>
      `<option value="${esc(o.key)}"${o.key === selectedForceKey ? " selected" : ""}>${esc(o.label)}</option>`
    ).join("");

    slot.innerHTML = `
      <div class="card dbg-card">
        <div class="dbg-header">
          <h2 style="margin:0;color:#fde68a;">Panel Testing (DEBUG MODE AKTIF)</h2>
          <span class="badge badge-warn">DEBUG MODE AKTIF &middot; Metadata Only</span>
        </div>
        <p class="dbg-note">Hanya mengubah metadata <code>work_office.json</code> (shift simulasi <code>DEBUG_SKIPPED</code>); tanpa mutasi ke <code>bank_ledger.json</code>, <code>treasury</code>, maupun <code>company_cash</code>.</p>
        <div class="dbg-feedback" id="dbg-feedback">${feedbackHtml}</div>

        <div class="dbg-step">
          <div class="dbg-step-title">Langkah 1 &mdash; Target Karyawan</div>
          <div class="dbg-target-row">
            <label class="fld">Pilih worker_id
              <select id="dbg-worker-select">
                <option value="">-- Pilih karyawan --</option>
                ${empOpts}
              </select>
            </label>
            <label class="fld">Atau ketik worker_id baru
              <input type="text" id="dbg-worker-custom" value="${esc(customWorker)}" placeholder="mis. andi" />
            </label>
          </div>
          <div class="dbg-summary-strip" id="dbg-worker-summary">${renderSummaryStrip(activeTarget())}</div>
        </div>

        <div class="dbg-step">
          <div class="dbg-step-title">Langkah 2 &mdash; Aksi Cepat</div>
          <div class="dbg-quick-grid">
            <div class="dbg-subcard">
              <div class="dbg-subcard-title">Reset Shift Harian</div>
              <p class="dbg-subcard-desc">Bebaskan slot shift hari ini (WIB) agar worker dapat langsung memulai shift baru. Shift <code>PAID</code> tetap aman sebagai arsip audit.</p>
              <div class="dbg-stack-actions">
                <button type="button" class="btn btn-primary" data-dbg-reset-shift="today">Reset Shift Hari Ini</button>
                <button type="button" class="btn dbg-btn-sm" data-dbg-reset-shift="debug_only">Bersihkan Shift Dummy <code>DEBUG_SKIPPED</code></button>
              </div>
            </div>
            <div class="dbg-subcard">
              <div class="dbg-subcard-title">Preset Promosi</div>
              <div class="dbg-preset-grid">
                <button type="button" class="dbg-preset-btn" data-dbg-preset="promo_junior">
                  <span class="dbg-preset-title">Promosi Junior</span>
                  <span class="dbg-preset-sub">PERMANENT &middot; junior_1 &middot; 10 shift &middot; 85%</span>
                </button>
                <button type="button" class="dbg-preset-btn" data-dbg-preset="promo_senior">
                  <span class="dbg-preset-title">Promosi Senior</span>
                  <span class="dbg-preset-sub">PERMANENT &middot; senior_1 &middot; 50 shift &middot; 88%</span>
                </button>
                <button type="button" class="dbg-preset-btn" data-dbg-preset="senior_3_hrd">
                  <span class="dbg-preset-title">Siap Angkat HRD</span>
                  <span class="dbg-preset-sub">PERMANENT &middot; senior_3</span>
                </button>
                <button type="button" class="dbg-preset-btn" data-dbg-preset="reset_promotion">
                  <span class="dbg-preset-title">Reset Promosi / Cooldown</span>
                  <span class="dbg-preset-sub">Hapus cooldown &amp; reset ujian</span>
                </button>
              </div>
            </div>
          </div>
        </div>

        <div class="dbg-step">
          <div class="dbg-step-title">Langkah 3 &mdash; Pengujian Lanjutan</div>
          <div class="dbg-advanced-grid">
            <div class="dbg-subcard">
              <div class="dbg-subcard-title">Paksa Ujian Promosi</div>
              <p class="dbg-subcard-desc">Pilih mode ujian promosi untuk langsung dijalankan oleh target karyawan.</p>
              <div class="dbg-inline-form">
                <select id="dbg-force-mode-select">${forceOptHtml}</select>
                <button type="button" class="btn btn-primary" id="btn-dbg-force-exam">Mulai Ujian</button>
              </div>
            </div>
            <details class="dbg-subcard dbg-details" id="dbg-custom-details"${customFormOpen ? " open" : ""}>
              <summary>Form Custom State</summary>
              <form id="dbg-custom-form">
                <div class="dbg-custom-grid">
                  <label class="fld">Status
                    <select id="dbg-status">
                      <option value="PERMANENT">PERMANENT</option>
                      <option value="PROBATION">PROBATION</option>
                    </select>
                  </label>
                  <label class="fld">Tier
                    <select id="dbg-tier">${tierOpts}</select>
                  </label>
                  <label class="fld">Jumlah Shift
                    <input type="number" id="dbg-shifts" min="0" max="500" value="10" />
                  </label>
                  <label class="fld">Akurasi (%)
                    <input type="number" id="dbg-accuracy" min="0" max="100" step="0.5" value="85" />
                  </label>
                </div>
                <div class="dbg-checks">
                  <div style="display:flex;flex-wrap:wrap;gap:10px;">
                    <label class="dbg-check-label"><input type="checkbox" id="dbg-clear-cd" /> Hapus Cooldown</label>
                    <label class="dbg-check-label"><input type="checkbox" id="dbg-reset-promo" /> Reset Promosi</label>
                  </div>
                  <button type="submit" class="btn btn-primary">Terapkan</button>
                </div>
              </form>
            </details>
          </div>
        </div>
      </div>`;

    const selEl = document.getElementById("dbg-worker-select");
    const customEl = document.getElementById("dbg-worker-custom");
    const summaryEl = document.getElementById("dbg-worker-summary");
    const detailsEl = document.getElementById("dbg-custom-details");
    const forceSelEl = document.getElementById("dbg-force-mode-select");

    const syncSummary = () => {
      if (summaryEl) summaryEl.innerHTML = renderSummaryStrip(activeTarget());
    };

    if (selEl) {
      selEl.addEventListener("change", () => {
        selectedWorker = (selEl.value || "").trim();
        if (selectedWorker && customEl) {
          customWorker = "";
          customEl.value = "";
        }
        syncSummary();
      });
    }

    if (customEl) {
      customEl.addEventListener("input", () => {
        customWorker = customEl.value || "";
        syncSummary();
      });
    }

    if (detailsEl) {
      detailsEl.addEventListener("toggle", () => {
        customFormOpen = detailsEl.open;
      });
    }

    if (forceSelEl) {
      forceSelEl.addEventListener("change", () => {
        selectedForceKey = forceSelEl.value || "advanced_quiz";
      });
    }

    const setFeedback = (msg, kind = "ok") => {
      lastFeedback = { msg, kind };
      showToast(msg, kind);
      const fbEl = document.getElementById("dbg-feedback");
      if (fbEl) {
        const cls = kind === "bad" ? "notice-bad" : (kind === "warn" ? "notice-warn" : "notice-ok");
        fbEl.innerHTML = `<div class="notice ${cls}">${esc(msg)}</div>`;
      }
    };

    const keepWorkerAfterSuccess = (wid, nextState) => {
      const nextEmps = (nextState && nextState.employees) || [];
      if (nextEmps.some((e) => e.worker_id === wid)) {
        selectedWorker = wid;
        customWorker = "";
      } else {
        customWorker = wid;
      }
    };

    const requireTarget = () => {
      const wid = activeTarget();
      if (!wid) {
        setFeedback("Pilih atau ketik worker_id terlebih dahulu.", "warn");
        return "";
      }
      return wid;
    };

    slot.querySelectorAll("[data-dbg-reset-shift]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const wid = requireTarget();
        if (!wid) return;
        const mode = btn.dataset.dbgResetShift || "today";
        try {
          const data = await api("/work/office/api/admin/debug/shift/reset", "POST", {
            worker_id: wid,
            mode,
          });
          keepWorkerAfterSuccess(wid, data.state);
          lastFeedback = { msg: data.message || "Shift harian berhasil direset.", kind: "ok" };
          showToast(lastFeedback.msg, "ok");
          render(data.state);
        } catch (err) {
          setFeedback(err.message, "bad");
        }
      });
    });

    slot.querySelectorAll("[data-dbg-preset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const wid = requireTarget();
        if (!wid) return;
        try {
          const data = await api("/work/office/api/admin/debug/employee-state", "POST", {
            worker_id: wid,
            preset: btn.dataset.dbgPreset,
          });
          keepWorkerAfterSuccess(wid, data.state);
          lastFeedback = { msg: data.message || "Preset debug diterapkan.", kind: "ok" };
          showToast(lastFeedback.msg, "ok");
          render(data.state);
        } catch (err) {
          setFeedback(err.message, "bad");
        }
      });
    });

    const form = document.getElementById("dbg-custom-form");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const wid = requireTarget();
        if (!wid) return;
        try {
          const data = await api("/work/office/api/admin/debug/employee-state", "POST", {
            worker_id: wid,
            status: document.getElementById("dbg-status").value,
            tier: document.getElementById("dbg-tier").value,
            completed_shifts: parseInt(document.getElementById("dbg-shifts").value, 10),
            accuracy_pct: parseFloat(document.getElementById("dbg-accuracy").value),
            clear_cooldown: document.getElementById("dbg-clear-cd").checked,
            reset_promotion: document.getElementById("dbg-reset-promo").checked,
          });
          keepWorkerAfterSuccess(wid, data.state);
          lastFeedback = { msg: data.message || "Custom state debug diterapkan.", kind: "ok" };
          showToast(lastFeedback.msg, "ok");
          render(data.state);
        } catch (err) {
          setFeedback(err.message, "bad");
        }
      });
    }

    const forceBtn = document.getElementById("btn-dbg-force-exam");
    if (forceBtn) {
      forceBtn.addEventListener("click", async () => {
        const wid = requireTarget();
        if (!wid) return;
        const raw = (forceSelEl && forceSelEl.value) || "advanced_quiz";
        selectedForceKey = raw;
        const parts = raw.split(":");
        const payload = {
          worker_id: wid,
          forced_mode: parts[0],
        };
        if (parts[1]) {
          payload.forced_rapid_variant = parts[1];
        }
        try {
          const data = await api("/work/office/api/admin/debug/promotion/force-exam", "POST", payload);
          keepWorkerAfterSuccess(wid, data.state);
          lastFeedback = { msg: data.message || "Ujian promosi berhasil dipicu.", kind: "ok" };
          showToast(lastFeedback.msg, "ok");
          render(data.state);
        } catch (err) {
          setFeedback(err.message, "bad");
        }
      });
    }
  };
})();
"""


def _render_office_page(state: Mapping[str, Any], csrf_token: str, role_label: str) -> str:
    safe_state = _strip_secret_keys(dict(state))
    boot_json = json.dumps({"state": safe_state, "csrf": csrf_token}, ensure_ascii=False).replace("</", "<\\/")
    debug_script = ""
    if safe_state.get("mode") == "admin":
        debug_script = f"\n  <script>{_OFFICE_DEBUG_TOGGLE_JS}</script>"
        if safe_state.get("debug_mode_enabled") is True:
            debug_script += f"\n  <script>{_OFFICE_DEBUG_ADMIN_JS}</script>"
    return f"""<!doctype html>
<html lang="id">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Celeste Office — /work/office</title>
  <style>{_OFFICE_CSS}</style>
</head>
<body>
  <div class="wrap">
    <header class="topbar">
      <div>
        <div class="brand">CELESTE OFFICE &mdash; /work/office</div>
        <div class="brand-sub">{html.escape(role_label)}</div>
      </div>
      <nav class="nav">
        <a class="btn" href="/work/">Kembali ke Work Hub</a>
        <a class="btn" href="/bank/">Celeste Bank</a>
        <a class="btn" href="/app/">AI Studio</a>
      </nav>
    </header>
    <div id="toast"></div>
    <main id="office-root"></main>
  </div>
  <script id="office-boot" type="application/json">{boot_json}</script>{debug_script}
  <script>{_OFFICE_JS}</script>
</body>
</html>"""


# ═══════════════════════════════════════════════════════════════
# RUTE HTML (/work/office)
# ═══════════════════════════════════════════════════════════════

def _handle_office_page(request: Request):
    role, ctx, err, token = _resolve_session(request)
    if role is None or ctx is None:
        accept = (request.headers.get("accept") or "").lower()
        if "application/json" in accept:
            return _json_response({"ok": False, "error": err or "Belum login."}, status_code=401)
        return RedirectResponse(url="/work/", status_code=303, headers=_NO_STORE_HEADERS)

    try:
        csrf_token = compute_office_csrf_token(token)
        if role == "work_admin":
            actor = str(ctx.get("username") or "work_admin")
            state = _build_admin_state(actor)
            role_label = f"Panel HRD & Admin · Masuk sebagai {actor}"
        else:
            worker_id = str(ctx.get("bank_username") or "").strip().lower()
            state = _build_user_state(worker_id)
            role_label = f"Portal Karyawan · Masuk sebagai {worker_id}"
        return HTMLResponse(
            content=_render_office_page(state, csrf_token, role_label),
            status_code=200,
            headers=_HTML_SECURITY_HEADERS,
        )
    except Exception:
        _logger.exception("Gagal merender halaman /work/office")
        return HTMLResponse(
            content="<h1>Terjadi kesalahan sementara pada /work/office.</h1>",
            status_code=500,
            headers=_HTML_SECURITY_HEADERS,
        )


@router.get("")
def office_page_no_slash(request: Request):
    return _handle_office_page(request)


@router.get("/")
def office_page_with_slash(request: Request):
    return _handle_office_page(request)


# ═══════════════════════════════════════════════════════════════
# RUTE API USER (/work/office/api/*)
# ═══════════════════════════════════════════════════════════════

@router.get("/api/state")
def api_get_state(request: Request):
    role, ctx, token, err_resp = _require_auth_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    try:
        csrf_token = compute_office_csrf_token(token)
        if role == "work_admin":
            state = _build_admin_state(str(ctx.get("username") or "work_admin"))
        else:
            state = _build_user_state(str(ctx.get("bank_username") or "").strip().lower())
        return _json_response({"ok": True, "csrf_token": csrf_token, "state": state})
    except Exception:
        _logger.exception("Gagal mengambil state /work/office")
        return _json_response({"ok": False, "error": "Gagal memuat status kantor."}, 500)


@router.post("/api/apply")
async def api_apply(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    tier_id = str(body.get("tier_id") or "junior_1").strip()
    try:
        emp = wos.apply_for_office(worker_id, tier_id)
        return _json_response({
            "ok": True,
            "message": f"Lamaran tier '{tier_id}' berhasil dikirim. Silakan kerjakan tes masuk.",
            "employee": emp,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memproses lamaran /work/office")
        return _json_response({"ok": False, "error": "Gagal memproses lamaran."}, 500)


@router.post("/api/test/submit")
async def api_submit_entrance_test(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    try:
        result = wos.submit_entrance_test(worker_id, body.get("answers"))
        msg = (
            f"Lulus tes masuk ({result['correct_count']}/{result['total_questions']})! Menunggu persetujuan HRD."
            if result.get("passed")
            else f"Belum lulus ({result['correct_count']}/{result['total_questions']}). Cooldown sampai {result.get('cooldown_until_wib')} WIB."
        )
        return _json_response({
            "ok": True,
            "message": msg,
            "result": result,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menilai tes masuk /work/office")
        return _json_response({"ok": False, "error": "Gagal menilai tes masuk."}, 500)


@router.post("/api/shift/start")
async def api_start_shift(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    try:
        wop.assert_payroll_gates_open()
        shift = wos.start_daily_shift(worker_id)
        return _json_response({
            "ok": True,
            "message": "Shift harian dimulai. Selesaikan 3 tugas yang diberikan.",
            "shift": shift,
            "state": _build_user_state(worker_id),
        })
    except wop.WorkOfficeFreezeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 503)
    except wos.WorkOfficeInsufficientCashError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 409)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memulai shift /work/office")
        return _json_response({"ok": False, "error": "Gagal memulai shift harian."}, 500)


@router.post("/api/shift/submit")
async def api_submit_shift(request: Request):
    try:
        wop.assert_payroll_gates_open()
    except wop.WorkOfficeFreezeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 503)

    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    shift_id = str(body.get("shift_id") or "").strip()
    try:
        result = wos.submit_daily_shift(worker_id, shift_id, body.get("answers"))
        payroll_result = None
        cfg = wos.get_office_config()
        msg = (
            f"Shift selesai ({result['correct_count']}/3 benar, akurasi {result['accuracy_score']}%)."
        )
        if cfg.get("pay_period_mode") == "daily":
            try:
                payroll_result = wop.pay_completed_shift(
                    shift_id,
                    actor=worker_id,
                    bank_username=worker_id,
                )
                msg += f" Gaji bersih {_fmt_rp(payroll_result['net_rp'])} telah dibayarkan."
            except wos.WorkOfficeError as pay_exc:
                msg += f" Pembayaran gaji ditunda: {pay_exc}"
            except Exception:
                _logger.exception("Gagal membayar payroll harian shift %s", shift_id)
                msg += " Pembayaran gaji ditunda sementara."
        if result.get("promoted_to_permanent"):
            msg += " Selamat, Anda dipromosikan menjadi karyawan PERMANENT!"
        return _json_response({
            "ok": True,
            "message": msg,
            "result": result,
            "payroll": payroll_result,
            "state": _build_user_state(worker_id),
        })
    except wop.WorkOfficeFreezeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 503)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal mengirim jawaban shift /work/office")
        return _json_response({"ok": False, "error": "Gagal mengirim jawaban shift."}, 500)


# ═══════════════════════════════════════════════════════════════
# RUTE API PROMOSI KARYAWAN (/work/office/api/promotion/*)
# ═══════════════════════════════════════════════════════════════

@router.get("/api/promotion/status")
def api_promotion_status(request: Request):
    worker_id, _token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    try:
        emp = wos.get_employee_profile(worker_id)
        promotion = wopromo.get_promotion_status(worker_id) if emp is not None else None
        return _json_response({
            "ok": True,
            "promotion": promotion,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memuat status promosi /work/office")
        return _json_response({"ok": False, "error": "Gagal memuat status promosi."}, 500)


@router.post("/api/promotion/exam/start")
async def api_promotion_exam_start(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    try:
        res = wopromo.start_promotion_exam(worker_id)
        return _json_response({
            "ok": True,
            "message": "Sesi ujian promosi siap dikerjakan.",
            "result": res,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeAntiCheatError as exc:
        return _json_response({"ok": False, "error": str(exc), "state": _build_user_state(worker_id)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memulai ujian promosi /work/office")
        return _json_response({"ok": False, "error": "Gagal memulai ujian promosi."}, 500)


@router.post("/api/promotion/exam/quiz/submit")
async def api_promotion_quiz_submit(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    try:
        res = wopromo.submit_advanced_quiz(
            worker_id,
            body.get("answers"),
            nonce=body.get("nonce"),
        )
        if res.get("timed_out"):
            msg = f"Waktu ujian habis. Cooldown promosi hingga {res.get('promotion_cooldown_until')} WIB."
        elif res.get("passed"):
            msg = f"Lulus kuis analisis ({res['correct_count']}/{res['total_questions']})!"
        else:
            msg = f"Belum lulus ({res['correct_count']}/{res['total_questions']}). Cooldown hingga {res.get('promotion_cooldown_until')} WIB."
        return _json_response({
            "ok": True,
            "message": msg,
            "result": res,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeAntiCheatError as exc:
        return _json_response({"ok": False, "error": str(exc), "state": _build_user_state(worker_id)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menilai kuis promosi /work/office")
        return _json_response({"ok": False, "error": "Gagal menilai ujian promosi."}, 500)


@router.post("/api/promotion/exam/vault/turn")
async def api_promotion_vault_turn(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    try:
        step_idx = _parse_optional_strict_int(body.get("step_index"), "step_index")
    except ValueError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    if step_idx is None:
        return _json_response({"ok": False, "error": "step_index wajib diisi."}, 400)
    try:
        res = wopromo.submit_vault_defense_turn(
            worker_id,
            body.get("actions"),
            step_index=step_idx,
            nonce=str(body.get("nonce") or ""),
        )
        if res.get("exam_finished"):
            msg = "Selamat! Anda menyelesaikan seluruh stage Vault Defense." if res.get("exam_passed") else "Ujian Vault Defense berakhir."
        else:
            msg = "Giliran Vault Defense selesai diproses."
        return _json_response({
            "ok": True,
            "message": msg,
            "result": res,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeAntiCheatError as exc:
        return _json_response({"ok": False, "error": str(exc), "state": _build_user_state(worker_id)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memproses giliran Vault Defense /work/office")
        return _json_response({"ok": False, "error": "Gagal memproses giliran Vault Defense."}, 500)


@router.post("/api/promotion/exam/rapid/action")
async def api_promotion_rapid_action(request: Request):
    worker_id, token, err_resp = _require_worker_api(request)
    if err_resp is not None or worker_id is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    try:
        step_idx = _parse_optional_strict_int(body.get("step_index"), "step_index")
        row = _parse_optional_strict_int(body.get("row"), "row")
        col = _parse_optional_strict_int(body.get("col"), "col")
        cell_index = _parse_optional_strict_int(body.get("cell_index"), "cell_index")
    except ValueError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    if step_idx is None:
        return _json_response({"ok": False, "error": "step_index wajib diisi."}, 400)
    try:
        res = wopromo.submit_rapid_validation_action(
            worker_id,
            step_index=step_idx,
            nonce=str(body.get("nonce") or ""),
            row=row,
            col=col,
            cell_index=cell_index,
        )
        if res.get("exam_finished"):
            msg = "Selamat! Anda lulus Rapid Validation." if res.get("exam_passed") else "Ujian Rapid Validation gagal."
        else:
            msg = "Tepat!" if res.get("hit") else "Meleset — perhatikan target."
        return _json_response({
            "ok": True,
            "message": msg,
            "result": res,
            "state": _build_user_state(worker_id),
        })
    except wos.WorkOfficeAntiCheatError as exc:
        return _json_response({"ok": False, "error": str(exc), "state": _build_user_state(worker_id)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memproses aksi Rapid Validation /work/office")
        return _json_response({"ok": False, "error": "Gagal memproses aksi Rapid Validation."}, 500)


# ═══════════════════════════════════════════════════════════════
# RUTE API HRD / ADMIN (/work/office/api/admin/*)
# ═══════════════════════════════════════════════════════════════

@router.get("/api/admin/overview")
def api_admin_overview(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    try:
        actor = str(ctx.get("username") or "work_admin")
        return _json_response({
            "ok": True,
            "csrf_token": compute_office_csrf_token(token),
            "state": _build_admin_state(actor),
        })
    except Exception:
        _logger.exception("Gagal memuat overview admin /work/office")
        return _json_response({"ok": False, "error": "Gagal memuat ringkasan HRD/Admin."}, 500)


@router.post("/api/admin/applications/approve")
async def api_admin_approve(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    tier_id = body.get("tier_id")
    try:
        salary = _parse_optional_strict_int(body.get("daily_salary_rp"), "daily_salary_rp")
    except ValueError:
        return _json_response({"ok": False, "error": "Nominal gaji harian harus bilangan bulat."}, 400)
    try:
        emp = wos.approve_application(
            worker_id,
            actor,
            tier_id=str(tier_id).strip() if tier_id not in (None, "") else None,
            daily_salary_rp=salary,
        )
        return _json_response({
            "ok": True,
            "message": f"Lamaran '{worker_id}' disetujui ke status PROBATION.",
            "employee": emp,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menyetujui lamaran /work/office")
        return _json_response({"ok": False, "error": "Gagal menyetujui lamaran."}, 500)


@router.post("/api/admin/applications/reject")
async def api_admin_reject(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    reason = str(body.get("reason") or "Ditolak oleh HRD").strip()
    try:
        emp = wos.reject_application(worker_id, actor, reason)
        return _json_response({
            "ok": True,
            "message": f"Lamaran '{worker_id}' telah ditolak.",
            "employee": emp,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menolak lamaran /work/office")
        return _json_response({"ok": False, "error": "Gagal menolak lamaran."}, 500)


@router.post("/api/admin/employees/remove")
async def api_admin_remove_employee(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    try:
        result = wos.remove_employee_data(worker_id, actor=actor)
        return _json_response({
            "ok": True,
            "message": f"Data karyawan '{worker_id}' dihapus; kuota diperbarui.",
            "result": result,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menghapus karyawan /work/office")
        return _json_response({"ok": False, "error": "Gagal menghapus data karyawan."}, 500)


@router.post("/api/admin/cash/topup")
async def api_admin_topup_cash(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    try:
        result = wop.topup_company_cash_to_cap(actor=actor)
        msg = (
            f"Kas perusahaan sudah berada di batas bulan {result['month_wib']} ({_fmt_rp(result['cap_rp'])})."
            if result.get("idempotent_noop")
            else f"Top-up kas berhasil: +{_fmt_rp(result['topup_rp'])}. Saldo kini {_fmt_rp(result['company_cash_after_rp'])}."
        )
        return _json_response({
            "ok": True,
            "message": msg,
            "result": result,
            "state": _build_admin_state(actor),
        })
    except wop.WorkOfficeFreezeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 503)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal top-up kas perusahaan /work/office")
        return _json_response({"ok": False, "error": "Gagal melakukan top-up kas perusahaan."}, 500)


@router.post("/api/admin/config")
async def api_admin_update_config(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    updates = {k: v for k, v in body.items() if k != "csrf_token"}
    try:
        cfg = wos.update_office_config(actor, updates)
        return _json_response({
            "ok": True,
            "message": "Konfigurasi /work/office berhasil diperbarui.",
            "config": cfg,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memperbarui konfigurasi /work/office")
        return _json_response({"ok": False, "error": "Gagal memperbarui konfigurasi."}, 500)


@router.post("/api/admin/payroll/pay")
async def api_admin_pay_shift(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    shift_id = str(body.get("shift_id") or "").strip()
    bank_username = body.get("bank_username")
    try:
        result = wop.pay_completed_shift(
            shift_id,
            actor=actor,
            bank_username=str(bank_username).strip() if bank_username not in (None, "") else None,
        )
        return _json_response({
            "ok": True,
            "message": f"Gaji shift '{shift_id}' dibayarkan (bersih {_fmt_rp(result['net_rp'])}).",
            "result": result,
            "state": _build_admin_state(actor),
        })
    except wop.WorkOfficeFreezeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 503)
    except wos.WorkOfficeInsufficientCashError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 409)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal membayar payroll shift /work/office")
        return _json_response({"ok": False, "error": "Gagal memproses pembayaran gaji."}, 500)


@router.post("/api/admin/promotions/approve")
async def api_admin_approve_promotion(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    try:
        salary = _parse_optional_strict_int(body.get("daily_salary_rp"), "daily_salary_rp")
    except ValueError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    try:
        emp = wos.approve_promotion(worker_id, actor, daily_salary_rp=salary)
        return _json_response({
            "ok": True,
            "message": f"Promosi '{worker_id}' disetujui ke tier '{emp['tier_id']}'.",
            "employee": emp,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menyetujui promosi /work/office")
        return _json_response({"ok": False, "error": "Gagal menyetujui promosi."}, 500)


@router.post("/api/admin/promotions/reject")
async def api_admin_reject_promotion(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    reason = str(body.get("reason") or "Ditolak oleh HRD").strip()
    apply_cd = body.get("apply_cooldown", False)
    if type(apply_cd) is not bool:
        return _json_response({"ok": False, "error": "apply_cooldown harus berupa boolean."}, 400)
    try:
        emp = wos.reject_promotion(worker_id, actor, reason, apply_cooldown=apply_cd)
        return _json_response({
            "ok": True,
            "message": f"Promosi '{worker_id}' ditolak; tier tidak berubah.",
            "employee": emp,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menolak promosi /work/office")
        return _json_response({"ok": False, "error": "Gagal menolak promosi."}, 500)


@router.post("/api/admin/hrd-slot/lock")
async def api_admin_set_hrd_slot_lock(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    actor = str(ctx.get("username") or "work_admin")
    locked = body.get("locked")
    if type(locked) is not bool:
        return _json_response({"ok": False, "error": "locked harus berupa boolean."}, 400)
    try:
        res = wos.set_hrd_slot_locked(actor, locked)
        return _json_response({
            "ok": True,
            "message": "Slot HRD dikunci." if locked else "Slot HRD dibuka untuk pengangkatan manual.",
            "result": res,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal mengubah kunci slot HRD /work/office")
        return _json_response({"ok": False, "error": "Gagal mengubah kunci slot HRD."}, 500)


@router.post("/api/admin/hrd/appoint")
async def api_admin_appoint_hrd(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    try:
        salary = _parse_optional_strict_int(body.get("daily_salary_rp"), "daily_salary_rp")
    except ValueError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    try:
        emp = wos.appoint_hrd_manual(worker_id, actor, daily_salary_rp=salary)
        return _json_response({
            "ok": True,
            "message": f"Karyawan '{worker_id}' diangkat ke tier simulasi HRD.",
            "employee": emp,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeQuotaError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 409)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal mengangkat HRD /work/office")
        return _json_response({"ok": False, "error": "Gagal mengangkat HRD."}, 500)


@router.post("/api/admin/hrd/demote")
async def api_admin_demote_hrd(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err
    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    reason_raw = body.get("reason")
    reason = str(reason_raw).strip() if reason_raw not in (None, "") else None
    try:
        salary = _parse_optional_strict_int(body.get("daily_salary_rp"), "daily_salary_rp")
    except ValueError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    try:
        emp = wos.demote_hrd_to_senior3(worker_id, actor, daily_salary_rp=salary, reason=reason)
        return _json_response({
            "ok": True,
            "message": f"Karyawan '{worker_id}' diturunkan ke tier senior_3.",
            "employee": emp,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeQuotaError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 409)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal menurunkan HRD /work/office")
        return _json_response({"ok": False, "error": "Gagal menurunkan HRD."}, 500)


# ═══════════════════════════════════════════════════════════════
# RUTE API MODE TESTING / DEBUG KHUSUS ADMIN
# (/work/office/api/admin/debug/*)
# ═══════════════════════════════════════════════════════════════

_DEBUG_PRESETS: Dict[str, Dict[str, Any]] = {
    "promo_junior": {
        "status": wos.STATUS_PERMANENT,
        "tier": "junior_1",
        "completed_shifts": 10,
        "accuracy_pct": 85,
        "clear_cooldown": True,
        "reset_promotion": True,
    },
    "promo_senior": {
        "status": wos.STATUS_PERMANENT,
        "tier": "senior_1",
        "completed_shifts": 50,
        "accuracy_pct": 88,
        "clear_cooldown": True,
        "reset_promotion": True,
    },
    "senior_3_hrd": {
        "status": wos.STATUS_PERMANENT,
        "tier": "senior_3",
        "clear_cooldown": True,
        "reset_promotion": True,
    },
    "reset_promotion": {
        "clear_cooldown": True,
        "reset_promotion": True,
    },
}


@router.post("/api/admin/debug/toggle")
async def api_admin_debug_toggle(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    enabled = body.get("enabled")
    if type(enabled) is not bool:
        return _json_response({"ok": False, "error": "enabled harus berupa boolean."}, 400)
    try:
        res = wos.set_debug_mode_enabled(actor, enabled)
        return _json_response({
            "ok": True,
            "message": "Mode Testing diaktifkan." if enabled else "Mode Testing dinonaktifkan.",
            "result": res,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal mengubah Mode Testing Admin /work/office")
        return _json_response({"ok": False, "error": "Gagal mengubah status Mode Testing."}, 500)


@router.post("/api/admin/debug/employee-state")
async def api_admin_debug_employee_state(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    preset = body.get("preset")
    if preset not in (None, ""):
        preset_key = str(preset).strip()
        if preset_key not in _DEBUG_PRESETS:
            return _json_response({"ok": False, "error": f"Preset debug tidak dikenal: '{preset_key}'."}, 400)
        params = dict(_DEBUG_PRESETS[preset_key])
    else:
        raw_status = body.get("status")
        raw_tier = body.get("tier")
        try:
            completed_shifts = _parse_optional_strict_int(body.get("completed_shifts"), "completed_shifts")
        except ValueError as exc:
            return _json_response({"ok": False, "error": str(exc)}, 400)

        raw_acc = body.get("accuracy_pct")
        acc_val: Optional[float | int] = None
        if raw_acc not in (None, ""):
            if isinstance(raw_acc, bool):
                return _json_response({"ok": False, "error": "accuracy_pct tidak boleh berupa boolean."}, 400)
            if isinstance(raw_acc, (int, float)):
                acc_val = raw_acc
            else:
                try:
                    acc_val = float(str(raw_acc).strip())
                except ValueError:
                    return _json_response({"ok": False, "error": "accuracy_pct harus berupa angka valid."}, 400)

        clear_cd = body.get("clear_cooldown", False)
        reset_promo = body.get("reset_promotion", False)
        if type(clear_cd) is not bool or type(reset_promo) is not bool:
            return _json_response({"ok": False, "error": "clear_cooldown dan reset_promotion harus berupa boolean."}, 400)

        params = {
            "status": str(raw_status).strip() if raw_status not in (None, "") else None,
            "tier": str(raw_tier).strip() if raw_tier not in (None, "") else None,
            "completed_shifts": completed_shifts,
            "accuracy_pct": acc_val,
            "clear_cooldown": clear_cd,
            "reset_promotion": reset_promo,
        }

    try:
        res = wos.debug_set_employee_state(worker_id, actor, **params)
        return _json_response({
            "ok": True,
            "message": f"State debug karyawan '{worker_id}' berhasil diperbarui (tanpa mutasi ledger).",
            "result": res,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeDebugDisabledError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memperbarui state debug karyawan /work/office")
        return _json_response({"ok": False, "error": "Gagal memperbarui state debug karyawan."}, 500)


@router.post("/api/admin/debug/promotion/force-exam")
async def api_admin_debug_force_exam(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    raw_mode = body.get("forced_mode")
    raw_variant = body.get("forced_rapid_variant")
    forced_mode = str(raw_mode).strip() if raw_mode not in (None, "") else None
    forced_variant = str(raw_variant).strip() if raw_variant not in (None, "") else None

    try:
        res = wopromo.debug_start_promotion_exam(
            worker_id,
            actor=actor,
            forced_mode=forced_mode,
            forced_rapid_variant=forced_variant,
        )
        return _json_response({
            "ok": True,
            "message": f"Ujian promosi '{worker_id}' berhasil dipicu (mode: {forced_mode or 'acak'}).",
            "result": res,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeDebugDisabledError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal memaksa mulai ujian promosi debug /work/office")
        return _json_response({"ok": False, "error": "Gagal memicu ujian promosi debug."}, 500)


@router.post("/api/admin/debug/shift/reset")
async def api_admin_debug_reset_shift(request: Request):
    ctx, token, err_resp = _require_admin_api(request)
    if err_resp is not None or ctx is None:
        return err_resp
    body, body_err = await _parse_json_body(request)
    if body_err is not None or body is None:
        return body_err
    csrf_err = _verify_origin_and_csrf(request, token, str(body.get("csrf_token") or ""))
    if csrf_err is not None:
        return csrf_err

    actor = str(ctx.get("username") or "work_admin")
    worker_id = str(body.get("worker_id") or "").strip()
    mode = str(body.get("mode") or "today").strip()
    raw_date = body.get("target_date_wib")
    target_date_wib = str(raw_date).strip() if raw_date not in (None, "") else None

    try:
        res = wos.debug_reset_daily_shift(
            worker_id,
            actor,
            target_date_wib=target_date_wib,
            mode=mode,
        )
        if mode == "debug_only":
            msg = (
                f"Pembersihan shift dummy '{worker_id}' selesai "
                f"({res['removed_count']} shift dummy/aktif dihapus; riwayat PAID tetap utuh)."
            )
        else:
            msg = (
                f"Slot shift harian '{worker_id}' ({res['target_date_wib']} WIB) direset "
                f"({res['released_count']} di-release, {res['removed_count']} dihapus; tanpa mutasi ledger)."
            )
        return _json_response({
            "ok": True,
            "message": msg,
            "result": res,
            "state": _build_admin_state(actor),
        })
    except wos.WorkOfficeDebugDisabledError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 403)
    except wos.WorkOfficeError as exc:
        return _json_response({"ok": False, "error": str(exc)}, 400)
    except Exception:
        _logger.exception("Gagal mereset shift harian debug /work/office")
        return _json_response({"ok": False, "error": "Gagal mereset shift harian debug."}, 500)


def install_work_office_routes(app: FastAPI) -> None:
    """Daftarkan router `/work/office` pada aplikasi FastAPI portal."""
    app.include_router(router)
