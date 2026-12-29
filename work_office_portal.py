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
/* Vault Defense (Mode 2 Ujian Promosi) */
.vd-kpi-grid {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px;
  margin-bottom: 12px;
}
.vd-kpi-sub { font-size: 0.72rem; color: var(--muted); margin-top: 3px; }
.vd-vault-bar {
  width: 100%; height: 6px; border-radius: 999px; margin-top: 7px;
  background: var(--panel); border: 1px solid var(--border); overflow: hidden;
}
.vd-vault-bar-fill {
  height: 100%; border-radius: 999px; background: var(--ok); transition: width 0.2s ease;
}
.vd-vault-bar-fill.is-warn { background: var(--warn); }
.vd-vault-bar-fill.is-bad { background: var(--bad); }
.vd-guide {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 12px; padding: 10px 14px; margin-bottom: 12px;
}
.vd-guide > summary {
  cursor: pointer; font-size: 0.84rem; font-weight: 700; color: var(--text);
  list-style: none; display: flex; align-items: center; justify-content: space-between;
  gap: 8px; user-select: none;
}
.vd-guide > summary::-webkit-details-marker { display: none; }
.vd-guide > summary::after {
  content: "+"; font-size: 1rem; color: var(--muted); line-height: 1;
}
.vd-guide[open] > summary::after { content: "−"; }
.vd-guide[open] > summary { margin-bottom: 10px; }
.vd-guide-grid {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 14px;
  font-size: 0.78rem; color: var(--text); line-height: 1.45;
}
.vd-guide-item {
  padding: 7px 9px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--panel);
}
.vd-guide-item strong { color: var(--accent); }
.vd-board-wrap {
  border: 1px solid var(--border); border-radius: 12px;
  background: var(--bg); padding: 10px; margin: 12px 0;
}
.vd-flow-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 6px; font-size: 0.74rem; color: var(--muted); margin-bottom: 8px;
}
.vd-flow-pill {
  display: inline-flex; align-items: center; gap: 5px; padding: 2px 8px;
  border-radius: 999px; border: 1px solid var(--border); background: var(--panel-soft);
  font-weight: 700; color: var(--text); font-size: 0.7rem;
}
.vd-flow-pill.spawn { border-color: rgba(248, 113, 113, 0.45); color: var(--bad); }
.vd-flow-pill.vault { border-color: rgba(52, 211, 153, 0.45); color: var(--ok); }
.vd-lane-head {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px; margin-bottom: 6px;
}
.vd-lane-lbl {
  display: flex; align-items: center; justify-content: space-between; gap: 4px;
  padding: 4px 8px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--panel-soft); font-size: 0.74rem; font-weight: 700;
  color: var(--text); min-width: 0;
}
.vd-lane-lbl span:last-child { font-size: 0.68rem; color: var(--muted); font-weight: 600; }
.vd-grid {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.vd-cell {
  min-width: 0; min-height: 88px; border: 1px solid var(--border); border-radius: 10px;
  background: var(--panel); padding: 8px; display: flex; flex-direction: column;
  justify-content: flex-start; gap: 6px; font-size: 0.76rem; overflow: hidden;
}
.vd-row-spawn {
  border-top: 2px solid var(--bad);
  background: linear-gradient(180deg, rgba(239, 68, 68, 0.10) 0%, var(--panel) 58%);
}
.vd-row-mid {
  background: var(--panel);
}
.vd-row-vault {
  border-bottom: 2px solid var(--ok);
  background: linear-gradient(0deg, rgba(16, 185, 129, 0.11) 0%, var(--panel) 58%);
}
.vd-cell-head {
  display: flex; align-items: center; justify-content: space-between; gap: 4px;
  min-width: 0;
}
.vd-cell-pos {
  color: var(--muted); font-size: 0.68rem; font-weight: 600;
  white-space: nowrap; font-variant-numeric: tabular-nums;
}
.vd-zone-tag {
  font-size: 0.63rem; font-weight: 700; padding: 1px 6px; border-radius: 999px;
  border: 1px solid var(--border); background: var(--panel-soft); color: var(--muted);
  white-space: nowrap;
}
.vd-zone-tag.spawn { color: var(--bad); border-color: rgba(248, 113, 113, 0.45); background: rgba(239, 68, 68, 0.12); }
.vd-zone-tag.vault { color: var(--ok); border-color: rgba(52, 211, 153, 0.45); background: rgba(16, 185, 129, 0.12); }
.vd-dir-hint { color: var(--muted); font-size: 0.7rem; line-height: 1; opacity: 0.75; }
.vd-unit-list { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
.vd-cell-empty {
  flex: 1; display: flex; align-items: center; justify-content: center;
  border-radius: 7px; border: 1px dashed var(--border); color: var(--muted);
  font-size: 0.7rem; opacity: 0.72; padding: 6px 4px; text-align: center;
}
.vd-unit-card {
  padding: 5px 7px; border-radius: 7px; border: 1px solid var(--border);
  display: flex; flex-direction: column; gap: 3px; min-width: 0;
}
.vd-unit-top {
  display: flex; align-items: center; justify-content: space-between; gap: 4px;
  font-size: 0.72rem; font-weight: 700; min-width: 0;
}
.vd-unit-name {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.vd-unit-stats {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 2px 6px; font-size: 0.67rem; color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.vd-enemy {
  background: rgba(239, 68, 68, 0.14);
  border-color: rgba(248, 113, 113, 0.48);
  color: var(--text);
}
.vd-enemy .vd-unit-top { color: var(--bad); }
.vd-enemy-heavy {
  background: rgba(245, 158, 11, 0.15);
  border-color: rgba(251, 191, 36, 0.58);
  color: var(--text);
}
.vd-enemy-heavy .vd-unit-top { color: var(--warn); }
.vd-defender {
  background: rgba(16, 185, 129, 0.14);
  border-color: rgba(52, 211, 153, 0.48);
  color: var(--text);
}
.vd-defender .vd-unit-top { color: var(--ok); }
.vd-defender-barrier {
  background: rgba(56, 189, 248, 0.13);
  border-color: rgba(56, 189, 248, 0.48);
  color: var(--text);
}
.vd-defender-barrier .vd-unit-top { color: var(--accent); }
.vd-hp-bar {
  width: 100%; height: 4px; border-radius: 999px;
  background: var(--bg); overflow: hidden;
}
.vd-hp-fill { height: 100%; border-radius: 999px; }
.vd-enemy .vd-hp-fill { background: var(--bad); }
.vd-enemy-heavy .vd-hp-fill { background: var(--warn); }
.vd-defender .vd-hp-fill { background: var(--ok); }
.vd-defender-barrier .vd-hp-fill { background: var(--accent); }
.vd-queued-preview {
  padding: 4px 6px; border-radius: 7px; border: 1px dashed var(--accent);
  background: rgba(56, 189, 248, 0.10); color: var(--accent);
  font-size: 0.68rem; font-weight: 700; text-align: center;
}
.vd-ap-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 8px; padding: 9px 12px; border-radius: 10px;
  border: 1px solid var(--border); background: var(--panel-soft); margin-bottom: 10px;
  font-size: 0.82rem; font-weight: 700; color: var(--text);
}
.vd-ap-bar.is-empty { border-color: rgba(251, 191, 36, 0.5); }
.vd-ap-pips { display: inline-flex; align-items: center; gap: 6px; }
.vd-ap-pip {
  width: 14px; height: 14px; border-radius: 999px;
  border: 1px solid var(--accent); background: var(--accent);
  transition: 0.15s ease;
}
.vd-ap-pip.spent {
  background: transparent; border-color: var(--muted); opacity: 0.55;
}
.vd-controls {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px; margin-bottom: 10px;
}
.vd-ctrl-group {
  background: var(--panel-soft); border: 1px solid var(--border);
  border-radius: 11px; padding: 11px 12px;
  display: flex; flex-direction: column; gap: 8px; min-width: 0;
}
.vd-ctrl-title {
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  font-size: 0.78rem; font-weight: 800; text-transform: uppercase;
  letter-spacing: 0.04em; color: var(--text);
}
.vd-ctrl-cost {
  font-size: 0.68rem; font-weight: 700; color: var(--accent);
  text-transform: none; letter-spacing: 0;
}
.vd-strike-row {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px;
}
.vd-strike-btn {
  display: flex; flex-direction: column; align-items: center; gap: 2px;
  padding: 8px 6px; min-width: 0; text-align: center;
}
.vd-strike-btn small { font-size: 0.68rem; font-weight: 600; color: var(--muted); }
.vd-deploy-fields {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px;
}
.vd-hint { font-size: 0.73rem; color: var(--muted); line-height: 1.35; margin: 0; }
.vd-hint.warn { color: var(--warn); }
.vd-hint.ok { color: var(--ok); }
.vd-queue {
  display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
  min-height: 30px; padding: 6px 8px; border-radius: 9px;
  border: 1px dashed var(--border); background: var(--panel);
}
.vd-q-chip {
  display: inline-flex; align-items: center; gap: 6px;
  padding: 4px 9px; border-radius: 999px; font-size: 0.74rem; font-weight: 700;
  border: 1px solid rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.14);
  color: var(--text); cursor: pointer; transition: 0.12s ease;
}
.vd-q-chip:hover { border-color: var(--bad); color: var(--bad); }
.vd-q-num {
  display: inline-flex; align-items: center; justify-content: center;
  width: 17px; height: 17px; border-radius: 999px;
  background: var(--accent); color: var(--bg); font-size: 0.66rem; font-weight: 800;
}
.vd-turn-actions {
  display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
}
.vd-turn-actions .btn-primary { flex: 1; min-width: 160px; }
.vd-log {
  background: var(--panel-soft); border: 1px solid var(--border); border-radius: 11px;
  padding: 11px 12px; font-size: 0.79rem; color: var(--text); margin-top: 10px;
}
.vd-log-head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 6px; margin-bottom: 8px;
}
.vd-log-list {
  list-style: none; margin: 0; padding: 0;
  display: flex; flex-direction: column; gap: 5px;
}
.vd-log-item {
  display: flex; align-items: flex-start; gap: 8px;
  padding: 6px 8px; border-radius: 7px; border: 1px solid var(--border);
  border-left: 3px solid var(--border); background: var(--panel); line-height: 1.38;
}
.vd-log-dmg { border-left-color: var(--bad); background: rgba(239, 68, 68, 0.08); }
.vd-log-atk { border-left-color: var(--accent); background: rgba(56, 189, 248, 0.07); }
.vd-log-def { border-left-color: var(--ok); background: rgba(16, 185, 129, 0.07); }
.vd-log-wave { border-left-color: var(--warn); background: rgba(245, 158, 11, 0.08); }
.vd-log-tag {
  flex-shrink: 0; font-size: 0.65rem; font-weight: 800; text-transform: uppercase;
  padding: 1px 6px; border-radius: 999px; border: 1px solid var(--border);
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
}
@media (max-width: 768px) {
  .dbg-quick-grid, .dbg-advanced-grid { grid-template-columns: 1fr; }
  .vd-controls, .vd-guide-grid { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .wrap { padding: 12px 10px 36px; }
  .topbar { padding: 12px; }
  .card { padding: 14px; }
  .vd-board-wrap { padding: 7px; }
  .vd-grid, .vd-lane-head { gap: 5px; }
  .vd-cell { min-height: 70px; padding: 5px; gap: 4px; }
  .vd-unit-card { padding: 4px 5px; }
  .vd-unit-top { font-size: 0.66rem; }
  .vd-unit-stats { font-size: 0.62rem; }
  .vd-cell-pos { font-size: 0.62rem; }
  .vd-zone-tag { font-size: 0.58rem; padding: 1px 4px; }
  .vd-strike-row { grid-template-columns: 1fr; }
  .vd-turn-actions .btn-primary, .vd-turn-actions .btn { width: 100%; }
  .rv-cell { min-height: 48px; font-size: 0.82rem; }
  .dbg-target-row, .dbg-preset-grid, .dbg-custom-grid { grid-template-columns: 1fr; }
  .dbg-inline-form { flex-direction: column; }
}
@media (max-width: 440px) {
  .vd-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; }
  .vd-kpi-grid .kpi { padding: 9px 10px; }
  .vd-kpi-grid .kpi-val { font-size: 0.98rem; }
  .vd-deploy-fields { grid-template-columns: 1fr; }
  .vd-lane-lbl { padding: 3px 5px; font-size: 0.68rem; }
  .vd-lane-lbl span:last-child { display: none; }
  .vd-zone-tag { display: none; }
  .vd-cell-empty { font-size: 0.62rem; padding: 4px 2px; }
  .vd-strike-row { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
  .vd-strike-btn { padding: 7px 4px; font-size: 0.74rem; }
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
  let vdGuideOpen = false;
  let rapidInFlight = false;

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

          const cells = [];
          for (let r = gridRows - 1; r >= 0; r -= 1) {
            const rowCls = r === gridRows - 1 ? "vd-row-spawn" : (r === 0 ? "vd-row-vault" : "vd-row-mid");
            for (let l = 0; l < gridLanes; l += 1) {
              const eHere = enemies.filter((e) => e.lane === l && e.row === r);
              const dHere = defenders.filter((d) => d.lane === l && d.row === r);
              const qHere = vdQueue.filter((a) => a.type === "deploy" && a.lane === l && a.row === r);
              const eHtml = eHere.map((e) => {
                const isHeavy = e.kind === "breaker";
                const eMax = vdEnemyMaxHp(e.kind, stageNum, e.hp);
                const ePct = Math.max(0, Math.min(100, Math.round((Number(e.hp || 0) / Math.max(1, eMax)) * 100)));
                const eIcon = isHeavy ? "◆" : "▲";
                const eName = isHeavy ? "Breaker" : "Intruder";
                return `
                  <div class="vd-unit-card ${isHeavy ? "vd-enemy-heavy" : "vd-enemy"}">
                    <div class="vd-unit-top"><span class="vd-unit-name">${eIcon} ${esc(eName)}</span><span>${esc(e.hp)}/${esc(eMax)}</span></div>
                    <div class="vd-unit-stats"><span>HP ${esc(e.hp)}</span><span>DMG ${esc(e.dmg)}</span></div>
                    <div class="vd-hp-bar"><div class="vd-hp-fill" style="width:${ePct}%;"></div></div>
                  </div>`;
              }).join("");
              const dHtml = dHere.map((d) => {
                const isBarrier = d.kind === "barrier";
                const dMax = vdDefenderMaxHp(d.kind, d.hp);
                const dPct = Math.max(0, Math.min(100, Math.round((Number(d.hp || 0) / Math.max(1, dMax)) * 100)));
                const dIcon = isBarrier ? "■" : "✦";
                const dName = isBarrier ? "Barrier" : "Sentinel";
                const dRole = isBarrier ? "Blokir" : "DMG 2";
                return `
                  <div class="vd-unit-card ${isBarrier ? "vd-defender-barrier" : "vd-defender"}">
                    <div class="vd-unit-top"><span class="vd-unit-name">${dIcon} ${esc(dName)}</span><span>${esc(d.hp)}/${esc(dMax)}</span></div>
                    <div class="vd-unit-stats"><span>HP ${esc(d.hp)}</span><span>${esc(dRole)}</span></div>
                    <div class="vd-hp-bar"><div class="vd-hp-fill" style="width:${dPct}%;"></div></div>
                  </div>`;
              }).join("");
              const qPreview = qHere.map((a) =>
                `<div class="vd-queued-preview">+ Antrean: ${esc(a.unit === "barrier" ? "Barrier" : "Sentinel")}</div>`
              ).join("");
              const zoneTag = r === gridRows - 1
                ? `<span class="vd-zone-tag spawn">Spawn</span>`
                : (r === 0 ? `<span class="vd-zone-tag vault">Brankas</span>` : `<span class="vd-dir-hint" aria-hidden="true">▼</span>`);
              const inner = (eHtml || dHtml || qPreview)
                ? `<div class="vd-unit-list">${eHtml}${dHtml}${qPreview}</div>`
                : `<div class="vd-cell-empty">Kosong</div>`;
              cells.push(`
                <div class="vd-cell ${rowCls}">
                  <div class="vd-cell-head">
                    <span class="vd-cell-pos">J${l}·B${r}</span>
                    ${zoneTag}
                  </div>
                  ${inner}
                </div>`);
            }
          }

          const laneHeaders = Array.from({ length: gridLanes }, (_, l) => {
            const cnt = enemies.filter((e) => e.lane === l).length;
            return `<div class="vd-lane-lbl"><span>J${l}</span><span>${cnt > 0 ? `${cnt} musuh` : "Aman"}</span></div>`;
          }).join("");

          const strikeBtns = Array.from({ length: gridLanes }, (_, l) => {
            const cnt = enemies.filter((e) => e.lane === l).length;
            const dis = !canFreezeAct || remAp < 1 ? "disabled" : "";
            const sub = cnt > 0 ? `${cnt} musuh · 3 DMG` : "Kosong";
            return `<button type="button" class="btn vd-strike-btn" data-vd-add='{"type":"strike","lane":${l}}' ${dis}><span>Strike J${l}</span><small>${esc(sub)}</small></button>`;
          }).join("");

          const selLane = Math.max(0, Math.min(gridLanes - 1, Number(vdDeployLane || 0)));
          const selRow = Math.max(0, Math.min(gridRows - 2, Number(vdDeployRow || 0)));
          const selUnit = vdDeployUnit === "barrier" ? "barrier" : "sentinel";
          const cellHasDef = defenders.some((d) => d.lane === selLane && d.row === selRow);
          const cellHasEnemy = enemies.some((e) => e.lane === selLane && e.row === selRow);
          const cellHasQueued = vdQueue.some((a) => a.type === "deploy" && a.lane === selLane && a.row === selRow);
          const laneHasQueuedStrike = vdQueue.some((a) => a.type === "strike" && a.lane === selLane);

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
                const txt = a.type === "strike" ? `Strike J${a.lane} (1 AP)`
                  : (a.type === "deploy" ? `Deploy ${a.unit === "barrier" ? "Barrier" : "Sentinel"} J${a.lane}·B${a.row} (1 AP)`
                    : (a.type === "repair" ? "Repair +3 HP (2 AP)" : "Pass (0 AP)"));
                return `<button type="button" class="vd-q-chip" data-vd-rm="${idx}" title="Hapus dari antrean"><span class="vd-q-num">${idx + 1}</span><span>${esc(txt)}</span><span aria-hidden="true">&times;</span></button>`;
              }).join("")
            : `<span class="brand-sub">Antrean kosong = <strong>Pass</strong> (lewati aksi pemain giliran ini).</span>`;

          const logItems = (cur.last_turn_log || []).map((line) => {
            const meta = vdLogMeta(line);
            return `<li class="vd-log-item ${meta.cls}"><span class="vd-log-tag">${esc(meta.tag)}</span><span>${esc(line)}</span></li>`;
          }).join("");

          const submitLabel = vdQueue.length ? `Eksekusi Giliran (${usedAp} AP)` : "Eksekusi Giliran (Pass)";

          body = progGrid + headerMeta + `
            <div class="vd-kpi-grid">
              <div class="kpi">
                <div class="kpi-lbl">Stage / Giliran</div>
                <div class="kpi-val">${esc(stageNum)}/${esc(totalStages)} &bull; T${esc(turnNum)}/${esc(maxTurns)}</div>
                <div class="vd-kpi-sub">Batas ${esc(maxTurns)} giliran/stage</div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">HP Brankas</div>
                <div class="kpi-val">${esc(vaultHp)} / ${esc(maxVaultHp)}</div>
                <div class="vd-vault-bar"><div class="vd-vault-bar-fill ${vaultBarCls}" style="width:${vaultPct}%;"></div></div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">Gelombang Tersisa</div>
                <div class="kpi-val">${esc(cur.remaining_waves_in_stage)}</div>
                <div class="vd-kpi-sub">Total 3 gelombang/stage</div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">AP Tersisa</div>
                <div class="kpi-val">${esc(remAp)} / ${esc(maxAp)} AP</div>
                <div class="vd-kpi-sub">Reset tiap giliran</div>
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

            <div class="vd-board-wrap">
              <div class="vd-flow-bar">
                <span class="vd-flow-pill spawn">&#9660; Baris 3: Spawn Musuh</span>
                <span>Arah ancaman: Spawn &rarr; Brankas</span>
                <span class="vd-flow-pill vault">&#9632; Baris 0: Brankas</span>
              </div>
              <div class="vd-lane-head">${laneHeaders}</div>
              <div class="vd-grid">${cells.join("")}</div>
            </div>

            <div class="vd-ap-bar ${remAp === 0 ? "is-empty" : ""}">
              <span>AP tersisa: <strong>${esc(remAp)} / ${esc(maxAp)}</strong> ${remAp === 0 ? "&middot; Siap eksekusi giliran" : ""}</span>
              <span class="vd-ap-pips" aria-label="Indikator AP">${apPips}</span>
            </div>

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

              <div class="vd-ctrl-group">
                <div class="vd-ctrl-title"><span>Kontrol Giliran</span><span class="vd-ctrl-cost">${esc(vdQueue.length)} aksi &middot; ${esc(usedAp)} AP</span></div>
                <div class="vd-queue" id="vd-queue">${qHtml}</div>
                <div class="vd-turn-actions">
                  <button type="button" class="btn" id="btn-vd-clear" ${vdQueue.length ? "" : "disabled"}>Reset Aksi</button>
                  <button type="button" class="btn btn-primary" id="btn-vd-submit" ${canFreezeAct ? "" : "disabled"}>${esc(submitLabel)}</button>
                </div>
              </div>
            </div>

            <div class="vd-log">
              <div class="vd-log-head">
                <strong>Log Giliran Terbaru</strong>
                <span class="badge badge-info">Stage ${esc(stageNum)} &middot; Giliran ${esc(turnNum)}</span>
              </div>
              <ul class="vd-log-list">${logItems}</ul>
            </div>`;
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

      const unitSel = document.getElementById("vd-unit");
      const laneSel = document.getElementById("vd-lane");
      const rowSel = document.getElementById("vd-row");
      if (unitSel) {
        unitSel.addEventListener("change", () => {
          vdDeployUnit = unitSel.value === "barrier" ? "barrier" : "sentinel";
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

      rootEl.querySelectorAll("[data-vd-add]").forEach((btn) => {
        btn.addEventListener("click", () => {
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
            render(s);
          } catch (_) {}
        });
      });
      const deployBtn = document.getElementById("btn-vd-deploy");
      if (deployBtn) {
        deployBtn.addEventListener("click", () => {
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
          render(s);
        });
      }
      const clearBtn = document.getElementById("btn-vd-clear");
      if (clearBtn) {
        clearBtn.addEventListener("click", () => { vdQueue = []; render(s); });
      }
      rootEl.querySelectorAll("[data-vd-rm]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = parseInt(btn.dataset.vdRm, 10);
          vdQueue.splice(idx, 1);
          render(s);
        });
      });
      const submitVdBtn = document.getElementById("btn-vd-submit");
      if (submitVdBtn) {
        submitVdBtn.addEventListener("click", async () => {
          const actions = vdQueue.length ? vdQueue : [{ type: "pass" }];
          try {
            const data = await api("/work/office/api/promotion/exam/vault/turn", "POST", {
              actions,
              step_index: curExam.step_index,
              nonce: curExam.nonce,
            });
            vdQueue = [];
            showToast(data.message || "Giliran diproses.", data.result && data.result.exam_passed === false ? "warn" : "ok");
            render(data.state);
          } catch (err) {
            showToast(err.message, "bad");
            if (err.state) render(err.state);
          }
        });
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
