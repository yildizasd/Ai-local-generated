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
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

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
            "vault_defense_junior_stages": int(cfg.get("vault_defense_junior_stages", 2)),
            "vault_defense_senior_stages": int(cfg.get("vault_defense_senior_stages", 3)),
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
  --vd-gold: #e7c97a;
  --vd-gold-bright: #f8e7b5;
  --vd-gold-dim: rgba(231, 201, 122, 0.36);
  --vd-gold-soft: rgba(231, 201, 122, 0.14);
  --vd-gold-glow: rgba(231, 201, 122, 0.22);
  --vd-bezel-bg: linear-gradient(180deg, rgba(16, 24, 43, 0.98) 0%, rgba(9, 14, 28, 0.99) 100%);
  --vd-corridor-spot: rgba(231, 201, 122, 0.06);
  --vd-tile-mesh: rgba(231, 201, 122, 0.045);
  --vd-vault-surface: linear-gradient(90deg, rgba(16, 185, 129, 0.14) 0%, rgba(231, 201, 122, 0.08) 28%, rgba(14, 165, 233, 0.16) 50%, rgba(231, 201, 122, 0.08) 72%, rgba(16, 185, 129, 0.14) 100%);
  --vd-glass-bg: rgba(17, 26, 46, 0.72);
  --vd-glass-bg-solid: rgba(17, 26, 46, 0.94);
  --vd-glass-dock-bg: rgba(15, 23, 42, 0.78);
  --vd-glass-dock-solid: rgba(15, 23, 42, 0.96);
  --vd-glass-border: rgba(148, 163, 184, 0.28);
  --vd-glass-hi: rgba(248, 250, 252, 0.08);
  --vd-glass-shadow: 0 8px 24px rgba(2, 6, 23, 0.34);
  --vd-reticle-strike: #f87171;
  --vd-reticle-sentinel: #34d399;
  --vd-reticle-barrier: #38bdf8;
  --vd-reticle-aegis: #2dd4bf;
  --vd-reticle-railgun: #c084fc;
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
/* Vault Defense (Mode 2 Ujian Promosi) — Sovereign Vault 2D Arena */
.vd-arena-shell {
  max-width: 920px; margin: 0 auto; width: 100%; min-width: 0;
}
.vd-kpi-grid {
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 7px;
  margin-bottom: 7px;
}
.vd-kpi-grid .kpi {
  padding: 7px 11px; border-radius: 10px;
  border-color: var(--vd-glass-border);
  border-top: 1px solid var(--vd-gold-dim);
  background: linear-gradient(180deg, rgba(231, 201, 122, 0.055) 0%, var(--vd-glass-bg) 100%);
  -webkit-backdrop-filter: blur(8px);
  backdrop-filter: blur(8px);
  box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
@supports not (backdrop-filter: blur(1px)) {
  .vd-kpi-grid .kpi { background: var(--vd-glass-bg-solid); }
}
@keyframes vd-kpi-hp-drop {
  0% { box-shadow: inset 0 0 0 1.5px rgba(248, 113, 113, 0.9), 0 0 16px rgba(239, 68, 68, 0.48); border-color: var(--bad); }
  100% { box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow); }
}
@keyframes vd-kpi-hp-heal {
  0% { box-shadow: inset 0 0 0 1.5px rgba(52, 211, 153, 0.9), 0 0 16px rgba(16, 185, 129, 0.48); border-color: var(--ok); }
  100% { box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow); }
}
@keyframes vd-ap-pop {
  0% { transform: scale(1); }
  45% { transform: scale(1.13); }
  100% { transform: scale(1); }
}
.vd-kpi-hp.is-hp-drop { animation: vd-kpi-hp-drop 0.46s ease-out; }
.vd-kpi-hp.is-hp-heal { animation: vd-kpi-hp-heal 0.52s ease-out; }
.vd-kpi-ap.is-ap-pop .kpi-val { display: inline-block; transform-origin: left center; animation: vd-ap-pop 0.24s ease-out; }
.vd-ap-pips.is-ap-pop .vd-ap-pip { animation: vd-ap-pop 0.24s ease-out; }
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
  position: relative;
  border: 1px solid var(--vd-gold-dim); border-radius: 15px;
  background:
    radial-gradient(ellipse 68% 36% at 50% 0%, rgba(248, 113, 113, 0.14) 0%, transparent 65%),
    radial-gradient(ellipse 56% 58% at 50% 42%, var(--vd-corridor-spot) 0%, transparent 72%),
    radial-gradient(ellipse 72% 38% at 50% 100%, rgba(52, 211, 153, 0.13) 0%, transparent 68%),
    var(--vd-bezel-bg);
  padding: 11px 12px 12px; margin: 7px 0 9px;
  overflow: hidden;
  box-shadow:
    inset 0 0 0 1px var(--vd-gold-soft),
    inset 0 1px 0 rgba(248, 231, 181, 0.24),
    inset 0 -1px 0 var(--vd-gold-soft),
    0 12px 32px rgba(2, 6, 23, 0.48),
    0 0 24px rgba(231, 201, 122, 0.07);
}
.vd-pbr-bg-canvas,
.vd-pbr-fx-canvas {
  position: absolute; inset: 0;
  width: 100%; height: 100%;
  pointer-events: none;
  border-radius: inherit;
  display: block;
}
.vd-pbr-bg-canvas { z-index: 0; }
.vd-pbr-fx-canvas { z-index: 8; pointer-events: none; }
.vd-board-wrap.has-canvas-fx:not(.is-3d) .vd-fx-float { display: none; }
@keyframes vd-shake-sm {
  0%, 100% { transform: translate(0, 0); }
  22% { transform: translate(-2px, 1px); }
  48% { transform: translate(2px, -1px); }
  74% { transform: translate(-1px, -1px); }
}
@keyframes vd-shake-md {
  0%, 100% { transform: translate(0, 0); }
  18% { transform: translate(-3.5px, 1.8px); }
  36% { transform: translate(3.2px, -2px); }
  58% { transform: translate(-2.2px, -1.4px); }
  78% { transform: translate(1.8px, 1px); }
}
.vd-board-wrap.vd-shake-sm { animation: vd-shake-sm 0.22s ease-out; }
.vd-board-wrap.vd-shake-md { animation: vd-shake-md 0.28s ease-out; }
.vd-board-dom { position: static; }
.vd-3d-viewport { position: relative; margin: 6px 0; border-radius: 10px; overflow: hidden; }
.vd-3d-canvas { display: block; width: 100%; height: clamp(248px, 78vw, 490px); }
.vd-3d-viewport[hidden], .vd-3d-canvas[hidden] { display: none; }
.vd-3d-overlay { position: absolute; inset: 0; z-index: 1; pointer-events: none; }
.vd-board-wrap.is-3d { display: flex; flex-direction: column; }
.vd-board-wrap.is-3d .vd-board-dom { display: contents; }
.vd-board-wrap.is-3d :is(.vd-grid, .vd-conduit-bridge, .vd-scanline, .vd-pbr-bg-canvas, .vd-pbr-fx-canvas) {
  display: none;
}
.vd-board-wrap:not(.is-3d) .vd-cam-bar { display: none !important; }
.vd-board-wrap.is-3d .vd-cam-bar { order: 1; }
.vd-board-wrap.is-3d .vd-3d-viewport { order: 2; }
.vd-board-wrap.is-3d .vd-vault-wall { order: 3; }
.vd-cam-bar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 6px; margin: 6px 0 2px; position: relative; z-index: 3;
}
.vd-cam-bar[hidden] { display: none !important; }
.vd-cam-group {
  display: inline-flex; align-items: center; gap: 4px;
}
.vd-cam-btn {
  display: inline-flex; align-items: center; justify-content: center;
  min-height: 28px; min-width: 34px; padding: 3px 10px;
  border-radius: 999px; font-family: inherit; font-size: 0.66rem; font-weight: 800;
  letter-spacing: 0.02em; border: 1px solid var(--border);
  background: var(--panel-soft); color: var(--muted); cursor: pointer;
  transition: border-color 0.14s ease, color 0.14s ease, background-color 0.14s ease;
}
.vd-cam-btn:hover:not(:disabled) { border-color: var(--accent); color: var(--text); }
.vd-cam-btn.is-active,
.vd-cam-btn[aria-pressed="true"] {
  border-color: var(--vd-gold);
  background: rgba(231, 201, 122, 0.18);
  color: var(--vd-gold-bright);
  box-shadow: 0 0 0 1px var(--vd-gold-soft);
}
.vd-cam-btn:disabled { opacity: 0.42; cursor: not-allowed; }
.vd-cam-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.vd-flow-bar,
.vd-lane-head,
.vd-grid,
.vd-conduit-bridge,
.vd-vault-wall {
  position: relative; z-index: 2;
}
.vd-board-wrap.has-pbr-bg { background: transparent; }
.vd-board-wrap.has-pbr-bg .vd-cell { background-color: rgba(17, 26, 46, 0.28); }
.vd-board-wrap.has-pbr-bg .vd-row-spawn {
  background:
    repeating-linear-gradient(-45deg, rgba(239, 68, 68, 0.06) 0 6px, transparent 6px 14px),
    linear-gradient(180deg, rgba(239, 68, 68, 0.16) 0%, rgba(239, 68, 68, 0.03) 58%, transparent 100%);
}
.vd-board-wrap.has-pbr-bg .vd-row-mid {
  background:
    radial-gradient(ellipse 90% 100% at 50% 0%, var(--vd-corridor-spot) 0%, transparent 72%),
    linear-gradient(90deg, rgba(56, 189, 248, 0.06) 0%, transparent 10%, transparent 90%, rgba(56, 189, 248, 0.06) 100%);
}
.vd-board-wrap.has-pbr-bg .vd-row-vault {
  background:
    radial-gradient(ellipse 85% 95% at 50% 100%, rgba(231, 201, 122, 0.10) 0%, transparent 70%),
    linear-gradient(0deg, rgba(16, 185, 129, 0.18) 0%, rgba(56, 189, 248, 0.06) 48%, transparent 100%);
}
.vd-board-wrap.has-pbr-bg .vd-vault-wall {
  background:
    repeating-linear-gradient(90deg, rgba(231, 201, 122, 0.04) 0 12px, transparent 12px 24px),
    var(--vd-vault-surface);
}
.vd-corner-orn {
  position: absolute; width: 20px; height: 20px;
  pointer-events: none; z-index: 3;
  color: var(--vd-gold); opacity: 0.72;
  filter: drop-shadow(0 0 4px var(--vd-gold-glow));
}
.vd-corner-orn.is-tl { top: 4px; left: 4px; }
.vd-corner-orn.is-tr { top: 4px; right: 4px; transform: scaleX(-1); }
.vd-corner-orn.is-bl { bottom: 4px; left: 4px; transform: scaleY(-1); }
.vd-corner-orn.is-br { bottom: 4px; right: 4px; transform: scale(-1, -1); }
.vd-scanline {
  position: absolute; left: 0; right: 0; top: 0; height: 22%;
  pointer-events: none; z-index: 1; opacity: 0.12;
  background: linear-gradient(180deg, transparent, rgba(56, 189, 248, 0.28) 50%, transparent);
  animation: vd-scan-sweep 6.5s linear infinite;
}
@keyframes vd-scan-sweep {
  0% { transform: translateY(-100%); }
  100% { transform: translateY(560%); }
}
.vd-mode-pill {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; border-radius: 999px;
  font-size: 0.64rem; font-weight: 800; letter-spacing: 0.02em;
  border: 1px solid var(--border); background: var(--panel-soft);
  color: var(--text); white-space: nowrap;
}
.vd-mode-pill.is-strike {
  border-color: rgba(248, 113, 113, 0.58);
  background: rgba(239, 68, 68, 0.16);
  color: var(--bad);
}
.vd-mode-pill.is-sentinel {
  border-color: rgba(52, 211, 153, 0.58);
  background: rgba(16, 185, 129, 0.16);
  color: var(--ok);
}
.vd-mode-pill.is-barrier {
  border-color: rgba(56, 189, 248, 0.58);
  background: rgba(56, 189, 248, 0.16);
  color: var(--accent);
}
.vd-mode-pill.is-aegis {
  border-color: rgba(45, 212, 191, 0.58);
  background: rgba(20, 184, 166, 0.18);
  color: #99f6e4;
}
.vd-mode-pill.is-railgun {
  border-color: rgba(192, 132, 252, 0.62);
  background: rgba(168, 85, 247, 0.18);
  color: #e9d5ff;
}
.vd-phase-banner {
  position: absolute; top: 34px; left: 50%; transform: translateX(-50%);
  z-index: 12; pointer-events: none;
  padding: 3px 12px; border-radius: 999px;
  font-size: 0.66rem; font-weight: 800; letter-spacing: 0.06em;
  text-transform: uppercase; white-space: nowrap;
  border: 1px solid var(--accent);
  background: rgba(11, 17, 32, 0.92); color: var(--text);
  box-shadow: 0 4px 14px rgba(2, 6, 23, 0.65);
  animation: vd-banner-in 0.24s ease-out;
}
.vd-phase-banner.is-warn { border-color: var(--warn); color: var(--warn); }
.vd-phase-banner.is-bad { border-color: var(--bad); color: var(--bad); }
.vd-phase-banner.is-ok { border-color: var(--ok); color: var(--ok); }
@keyframes vd-banner-in {
  0% { opacity: 0; transform: translate(-50%, -6px) scale(0.94); }
  100% { opacity: 1; transform: translate(-50%, 0) scale(1); }
}
.vd-stage-clear-banner {
  position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
  z-index: 14; pointer-events: none;
  padding: 8px 18px; border-radius: 12px;
  border: 1.5px solid var(--ok);
  background: rgba(11, 17, 32, 0.92);
  color: var(--ok); text-align: center;
  box-shadow: 0 8px 26px rgba(2, 6, 23, 0.7), 0 0 18px rgba(52, 211, 153, 0.35);
  animation: vd-stage-clear-pop 0.95s ease-out forwards;
}
.vd-stage-clear-title {
  font-size: 0.88rem; font-weight: 900; letter-spacing: 0.1em;
  text-transform: uppercase; line-height: 1.2;
}
.vd-stage-clear-sub {
  font-size: 0.66rem; font-weight: 700; color: var(--text);
  margin-top: 2px; letter-spacing: 0.04em;
}
@keyframes vd-stage-clear-pop {
  0% { opacity: 0; transform: translate(-50%, -50%) scale(0.84); }
  18% { opacity: 1; transform: translate(-50%, -50%) scale(1.04); }
  32% { opacity: 1; transform: translate(-50%, -50%) scale(1); }
  78% { opacity: 1; transform: translate(-50%, -50%) scale(1); }
  100% { opacity: 0; transform: translate(-50%, -58%) scale(0.96); }
}
.vd-cinema-banner {
  position: absolute; left: 50%; top: 44%; transform: translate(-50%, -50%);
  z-index: 15; pointer-events: none;
  min-width: 210px; max-width: calc(100% - 28px);
  padding: 10px 22px; border-radius: 12px;
  border: 1px solid var(--vd-gold);
  background: linear-gradient(180deg, rgba(11, 17, 32, 0.94) 0%, rgba(17, 26, 46, 0.92) 100%);
  text-align: center;
  box-shadow:
    inset 0 0 0 1px var(--vd-gold-soft),
    0 12px 32px rgba(2, 6, 23, 0.78),
    0 0 22px var(--vd-gold-glow);
  animation: vd-cinema-pop 1.3s cubic-bezier(0.22, 1, 0.36, 1) forwards;
}
.vd-cinema-banner.is-royal {
  border-color: var(--vd-gold);
}
.vd-cinema-banner.is-boss {
  border-color: #fbbf24;
  background: linear-gradient(180deg, rgba(76, 5, 25, 0.94) 0%, rgba(15, 23, 42, 0.94) 100%);
  box-shadow:
    inset 0 0 0 1px rgba(251, 191, 36, 0.35),
    0 12px 34px rgba(2, 6, 23, 0.82),
    0 0 26px rgba(244, 63, 94, 0.42);
}
.vd-cinema-title {
  font-size: 0.92rem; font-weight: 900; letter-spacing: 0.14em;
  text-transform: uppercase; line-height: 1.2;
  color: var(--vd-gold-bright);
}
.vd-cinema-banner.is-boss .vd-cinema-title {
  color: #fef08a;
}
.vd-cinema-sub {
  font-size: 0.64rem; font-weight: 700; letter-spacing: 0.1em;
  text-transform: uppercase; color: var(--text);
  margin-top: 3px; opacity: 0.92;
}
@keyframes vd-cinema-pop {
  0% { opacity: 0; transform: translate(-50%, -44%) scale(0.88); }
  16% { opacity: 1; transform: translate(-50%, -50%) scale(1.03); }
  26% { opacity: 1; transform: translate(-50%, -50%) scale(1); }
  80% { opacity: 1; transform: translate(-50%, -50%) scale(1); }
  100% { opacity: 0; transform: translate(-50%, -56%) scale(0.97); }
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
.vd-view-toggle { display: inline-flex; gap: 3px; }
.vd-view-toggle [aria-pressed="true"] { border-color: var(--vd-gold); color: var(--text); }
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
  background: linear-gradient(180deg, rgba(239, 68, 68, 0.22) 0%, rgba(17, 26, 46, 0.72) 100%);
  -webkit-backdrop-filter: blur(8px);
  backdrop-filter: blur(8px);
  font-size: 0.72rem; font-weight: 800;
  color: var(--text); min-width: 0; overflow: hidden;
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
  box-shadow: inset 0 1px 0 var(--vd-glass-hi), inset 0 6px 14px -8px rgba(248, 113, 113, 0.58);
}
@supports not (backdrop-filter: blur(1px)) {
  .vd-lane-lbl { background: linear-gradient(180deg, rgba(239, 68, 68, 0.22) 0%, var(--vd-glass-bg-solid) 100%); }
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
  box-shadow: inset 2px 0 0 rgba(56, 189, 248, 0.12), inset -2px 0 0 rgba(56, 189, 248, 0.12);
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease;
}
.vd-cell::before {
  content: ""; position: absolute; inset: 3px;
  pointer-events: none; z-index: 1; opacity: 0.42;
  background:
    linear-gradient(var(--accent), var(--accent)) top left / 7px 1px no-repeat,
    linear-gradient(var(--accent), var(--accent)) top left / 1px 7px no-repeat,
    linear-gradient(var(--accent), var(--accent)) top right / 7px 1px no-repeat,
    linear-gradient(var(--accent), var(--accent)) top right / 1px 7px no-repeat,
    linear-gradient(var(--accent), var(--accent)) bottom left / 7px 1px no-repeat,
    linear-gradient(var(--accent), var(--accent)) bottom left / 1px 7px no-repeat,
    linear-gradient(var(--accent), var(--accent)) bottom right / 7px 1px no-repeat,
    linear-gradient(var(--accent), var(--accent)) bottom right / 1px 7px no-repeat;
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
    radial-gradient(ellipse 90% 100% at 50% 0%, var(--vd-corridor-spot) 0%, transparent 72%),
    repeating-linear-gradient(45deg, var(--vd-tile-mesh) 0 1px, transparent 1px 16px),
    repeating-linear-gradient(-45deg, var(--vd-tile-mesh) 0 1px, transparent 1px 16px),
    linear-gradient(90deg, rgba(56, 189, 248, 0.08) 0%, transparent 8%, transparent 92%, rgba(56, 189, 248, 0.08) 100%),
    var(--panel);
}
.vd-row-vault {
  border-radius: 0 0 6px 6px;
  border-bottom: 2px solid rgba(52, 211, 153, 0.68);
  border-left-color: rgba(231, 201, 122, 0.4);
  border-right-color: rgba(231, 201, 122, 0.4);
  background:
    radial-gradient(ellipse 85% 95% at 50% 100%, rgba(231, 201, 122, 0.1) 0%, transparent 70%),
    linear-gradient(90deg, rgba(52, 211, 153, 0.09) 0%, transparent 8%, transparent 92%, rgba(52, 211, 153, 0.09) 100%),
    linear-gradient(0deg, rgba(16, 185, 129, 0.18) 0%, rgba(56, 189, 248, 0.07) 48%, var(--panel) 100%);
  box-shadow: inset 0 -10px 18px -12px rgba(52, 211, 153, 0.58);
}
.vd-row-vault::after {
  background: linear-gradient(180deg, rgba(231, 201, 122, 0.16), rgba(56, 189, 248, 0.24), rgba(52, 211, 153, 0.52));
}
.vd-conduit-bridge {
  display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
  column-gap: 10px; height: 10px; pointer-events: none;
}
.vd-conduit-line {
  position: relative;
  width: 6px; height: 100%; margin: 0 auto;
  background: linear-gradient(180deg, rgba(52, 211, 153, 0.8), var(--vd-gold), rgba(56, 189, 248, 0.9));
  box-shadow: 0 0 10px rgba(52, 211, 153, 0.55), 0 0 6px var(--vd-gold-glow);
  border-radius: 2px;
}
.vd-conduit-rail {
  position: relative; width: 100%; height: 100%;
  border-left: 2px solid var(--vd-gold-dim);
  border-right: 2px solid var(--vd-gold-dim);
  background: linear-gradient(90deg, rgba(231, 201, 122, 0.06), transparent 22%, transparent 78%, rgba(231, 201, 122, 0.06));
  display: flex; align-items: stretch; justify-content: center;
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
  box-shadow: inset 0 0 0 1.5px rgba(56, 189, 248, 0.85), inset 0 0 18px rgba(56, 189, 248, 0.2);
}
.vd-cell-act-deploy:hover::before,
.vd-cell-act-deploy:focus-visible::before,
.vd-cell-act-strike:hover::before,
.vd-cell-act-strike:focus-visible::before,
.vd-cell.vd-strike-target::before,
.vd-cell.vd-hover-reticle::before {
  opacity: 0.98;
}
.vd-cell-act-strike:hover::before,
.vd-cell-act-strike:focus-visible::before,
.vd-cell.vd-strike-target::before {
  filter: drop-shadow(0 0 4px rgba(248, 113, 113, 0.85));
}
.vd-cell-act-deploy:hover::before,
.vd-cell-act-deploy:focus-visible::before {
  filter: drop-shadow(0 0 4px rgba(56, 189, 248, 0.85));
}
.vd-cell-act-strike:hover,
.vd-cell-act-strike:focus-visible {
  outline: none;
  box-shadow: inset 0 0 0 1.5px rgba(248, 113, 113, 0.84), inset 0 0 16px rgba(239, 68, 68, 0.2);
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
.vd-sight-pierce.vd-sight-origin::before,
.vd-sight-pierce.vd-sight-pass::before,
.vd-sight-pierce.vd-sight-target::before,
.vd-sight-hover.is-pierce::before {
  width: 3px;
  background: linear-gradient(180deg, rgba(233, 213, 255, 0.92), rgba(192, 132, 252, 0.72), rgba(168, 85, 247, 0.55));
  box-shadow: 0 0 10px rgba(192, 132, 252, 0.62);
}
.vd-sight-pierce.vd-sight-ghost.vd-sight-origin::before,
.vd-sight-pierce.vd-sight-ghost.vd-sight-pass::before,
.vd-sight-pierce.vd-sight-ghost.vd-sight-target::before,
.vd-sight-hover.is-pierce::before {
  background: repeating-linear-gradient(180deg, rgba(192, 132, 252, 0.88) 0 6px, transparent 6px 10px);
  box-shadow: 0 0 8px rgba(192, 132, 252, 0.45);
}
.vd-sight-pierce.vd-sight-target::after,
.vd-sight-pierce.vd-sight-same::after {
  border-color: rgba(192, 132, 252, 0.82);
  box-shadow: 0 0 12px rgba(192, 132, 252, 0.42);
}
.vd-lock-ring.is-pierce {
  border-color: #c084fc;
  box-shadow: 0 0 8px rgba(192, 132, 252, 0.45);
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
.vd-cell-queued-strike {
  box-shadow: inset 0 0 0 1.5px rgba(251, 191, 36, 0.72), inset 0 0 18px rgba(239, 68, 68, 0.18);
}
.vd-queued-strike-target {
  border-color: var(--warn) !important;
  box-shadow: 0 0 0 1px rgba(251, 191, 36, 0.55), 0 0 10px rgba(239, 68, 68, 0.36);
}
.vd-queued-strike-tag {
  position: absolute; top: 2px; left: 2px; z-index: 6;
  padding: 1px 4px; border-radius: 3px; font-size: 0.48rem; font-weight: 800;
  letter-spacing: 0.04em; text-transform: uppercase; pointer-events: none;
  background: rgba(239, 68, 68, 0.9); color: #fff7ed;
  border: 1px solid rgba(251, 191, 36, 0.75); line-height: 1.1;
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
.vd-sprite-svg { width: 44px; height: 44px; display: block; position: relative; z-index: 1; }
.vd-enemy .vd-sprite-svg,
.vd-enemy-heavy .vd-sprite-svg,
.vd-enemy-juggernaut .vd-sprite-svg {
  filter: drop-shadow(0 0 5px rgba(248, 113, 113, 0.36));
}
.vd-defender .vd-sprite-svg { filter: drop-shadow(0 0 4px rgba(52, 211, 153, 0.32)); }
.vd-defender-barrier .vd-sprite-svg { filter: drop-shadow(0 0 4px rgba(56, 189, 248, 0.34)); }
.vd-defender-aegis .vd-sprite-svg { filter: drop-shadow(0 0 4px rgba(45, 212, 191, 0.34)); }
.vd-defender-railgun .vd-sprite-svg { filter: drop-shadow(0 0 5px rgba(192, 132, 252, 0.38)); }
.vd-contact-shadow {
  position: absolute; bottom: 1px; left: 50%; transform: translateX(-50%);
  width: 32px; height: 7px; border-radius: 999px;
  background: radial-gradient(ellipse at center, rgba(2, 6, 23, 0.72) 0%, transparent 72%);
  pointer-events: none; z-index: 0;
}
.vd-lock-ring {
  position: absolute; inset: 1px; border-radius: 999px;
  border: 1.5px dashed var(--ok); opacity: 0.85;
  pointer-events: none; z-index: 2;
  animation: vd-lock-spin 5.5s linear infinite;
}
@keyframes vd-lock-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes vd-danger-pulse {
  0%, 100% { opacity: 0.28; }
  50% { opacity: 0.92; }
}
.vd-unit-card.is-near-vault::after {
  content: ""; position: absolute; inset: -1px; border-radius: inherit;
  border: 1.5px solid var(--bad);
  box-shadow: 0 0 10px rgba(248, 113, 113, 0.45);
  pointer-events: none;
  animation: vd-danger-pulse 1.5s ease-in-out infinite;
}
.vd-unit-card.is-vault-row::after {
  animation-duration: 0.85s;
}
.vd-unit-card.is-low-hp {
  border-color: var(--warn);
  box-shadow: 0 0 10px rgba(251, 191, 36, 0.34), inset 0 0 8px rgba(248, 113, 113, 0.16);
}
.vd-unit-card.is-low-hp .vd-hp-fill { background: var(--bad); }
.vd-unit-list.is-multi .vd-unit-card { min-width: 54px; padding: 2px 4px 3px; }
.vd-unit-list.is-multi .vd-sprite-wrap { width: 34px; height: 34px; }
.vd-unit-list.is-multi .vd-sprite-svg { width: 32px; height: 32px; }
.vd-unit-list.is-multi .vd-contact-shadow { width: 24px; height: 5px; }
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
.vd-enemy-juggernaut {
  background: radial-gradient(circle at 50% 32%, rgba(244, 63, 94, 0.34), rgba(76, 5, 25, 0.82));
  border-color: #fbbf24;
  box-shadow: 0 0 12px rgba(244, 63, 94, 0.38), inset 0 0 8px rgba(251, 191, 36, 0.16);
}
.vd-enemy-juggernaut .vd-role-pill { border-color: rgba(251, 191, 36, 0.7); color: #fef08a; }
.vd-boss-warn {
  display: inline-flex; align-items: center; gap: 2px;
  padding: 1px 4px; border-radius: 999px;
  font-size: 0.5rem; font-weight: 900; line-height: 1;
  letter-spacing: 0.04em; text-transform: uppercase;
  border: 1px solid rgba(251, 191, 36, 0.8);
  background: rgba(127, 29, 29, 0.92); color: #fde68a;
  margin-bottom: 1px; white-space: nowrap;
}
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
.vd-defender-aegis {
  background: radial-gradient(circle at 50% 35%, rgba(45, 212, 191, 0.24), rgba(17, 94, 89, 0.52));
  border-color: rgba(45, 212, 191, 0.62);
}
.vd-defender-aegis .vd-role-pill { border-color: rgba(45, 212, 191, 0.55); color: #99f6e4; }
.vd-defender-railgun {
  background: radial-gradient(circle at 50% 35%, rgba(192, 132, 252, 0.26), rgba(59, 7, 100, 0.58));
  border-color: rgba(192, 132, 252, 0.68);
}
.vd-defender-railgun .vd-role-pill { border-color: rgba(192, 132, 252, 0.58); color: #f3e8ff; }
.vd-hp-bar {
  width: 100%; height: 4px; border-radius: 999px;
  background: var(--bg); overflow: hidden;
  border: 1px solid rgba(148, 163, 184, 0.16);
}
.vd-hp-fill { height: 100%; border-radius: 999px; transition: width 0.2s ease; }
.vd-enemy .vd-hp-fill { background: var(--bad); }
.vd-enemy-heavy .vd-hp-fill { background: var(--warn); }
.vd-enemy-juggernaut .vd-hp-fill { background: linear-gradient(90deg, #f43f5e, #fbbf24); }
.vd-defender .vd-hp-fill { background: var(--ok); }
.vd-defender-barrier .vd-hp-fill { background: var(--accent); }
.vd-defender-aegis .vd-hp-fill { background: #2dd4bf; }
.vd-defender-railgun .vd-hp-fill { background: #c084fc; }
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
@keyframes vd-idle-juggernaut {
  0%, 100% { transform: scale(1, 1) translateY(0); }
  50% { transform: scale(1.06, 0.95) translateY(-1px); }
}
@keyframes vd-idle-railgun-coil {
  0%, 100% { opacity: 0.55; }
  50% { opacity: 1; }
}
@keyframes vd-core-pulse {
  0%, 100% { opacity: 0.62; transform: scale(0.9); }
  50% { opacity: 1; transform: scale(1.16); }
}
@keyframes vd-idle-defender {
  0%, 100% { transform: translateY(0); }
  50% { transform: translateY(-1.8px); }
}
@keyframes vd-reactor-cw {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
@keyframes vd-reactor-ccw {
  from { transform: rotate(360deg); }
  to { transform: rotate(0deg); }
}
.vd-ambient-intruder .vd-sprite-wrap { animation: vd-idle-intruder 2.2s ease-in-out infinite; }
.vd-ambient-breaker .vd-sprite-wrap { animation: vd-idle-breaker 1.9s ease-in-out infinite; }
.vd-ambient-juggernaut .vd-sprite-wrap { animation: vd-idle-juggernaut 1.7s ease-in-out infinite; }
.vd-ambient-sentinel .vd-sprite-wrap { animation: vd-idle-defender 2.8s ease-in-out infinite; }
.vd-ambient-barrier .vd-sprite-wrap { animation: vd-idle-defender 3.1s ease-in-out infinite; }
.vd-ambient-aegis .vd-sprite-wrap { animation: vd-idle-defender 2.6s ease-in-out infinite; }
.vd-ambient-railgun .vd-sprite-wrap { animation: vd-idle-defender 2.4s ease-in-out infinite; }
.vd-enemy-core-pulse {
  transform-box: fill-box; transform-origin: center;
  animation: vd-core-pulse 1.6s ease-in-out infinite;
}
.vd-reactor-ring-outer {
  transform-box: fill-box; transform-origin: center;
  animation: vd-reactor-cw 14s linear infinite;
}
.vd-reactor-ring-inner {
  transform-box: fill-box; transform-origin: center;
  animation: vd-reactor-ccw 9s linear infinite;
}
.vd-railgun-coil { animation: vd-idle-railgun-coil 1.5s ease-in-out infinite; }
.vd-aegis-shield { animation: vd-idle-barrier 2.1s ease-in-out infinite; }
.vd-aegis-hex-aura {
  transform-box: fill-box; transform-origin: center;
  animation: vd-idle-portal 2.4s ease-in-out infinite;
}
.vd-juggernaut-aura {
  transform-box: fill-box; transform-origin: center;
  animation: vd-danger-pulse 1.5s ease-in-out infinite;
}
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
  0% { opacity: 0.55; transform: translateY(var(--vd-step-y, -78px)); }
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
.vd-fx-advance { animation: vd-fx-advance 0.36s cubic-bezier(0.22, 1, 0.36, 1); }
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
.vd-fx-beam.is-aegis {
  width: 3px;
  background: linear-gradient(180deg, #ccfbf1, rgba(45, 212, 191, 0.95), rgba(20, 184, 166, 0.8));
  box-shadow: 0 0 10px rgba(45, 212, 191, 0.72);
}
.vd-fx-beam.is-railgun {
  width: 9px;
  background: linear-gradient(90deg, rgba(168, 85, 247, 0.35), #f5d0fe 32%, #ffffff 50%, #f5d0fe 68%, rgba(168, 85, 247, 0.35));
  box-shadow:
    0 0 10px rgba(245, 208, 254, 0.98),
    0 0 22px rgba(192, 132, 252, 0.92),
    0 0 38px rgba(126, 34, 206, 0.72);
  animation: vd-fx-beam 0.52s ease-out forwards;
}
.vd-fx-beam.is-railgun::after {
  content: ""; position: absolute; top: 0; bottom: 0; left: -6px; right: -6px;
  background: linear-gradient(180deg, rgba(233, 213, 255, 0.45), rgba(168, 85, 247, 0.25), rgba(233, 213, 255, 0.45));
  filter: blur(4px); pointer-events: none;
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
.vd-fx-sparks.is-aegis .vd-spark { background: #99f6e4; box-shadow: 0 0 6px #2dd4bf; }
.vd-fx-sparks.is-railgun .vd-spark { background: #e9d5ff; box-shadow: 0 0 8px #c084fc; }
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
/* Sovereign Vault Core Wall */
.vd-vault-wall {
  position: relative;
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 8px; margin-top: 0; padding: 7px 12px; border-radius: 11px;
  border: 1px solid var(--vd-gold-dim);
  border-top: 2px solid var(--vd-gold);
  background:
    repeating-linear-gradient(90deg, rgba(231, 201, 122, 0.045) 0 12px, transparent 12px 24px),
    var(--vd-vault-surface),
    var(--panel-soft);
  box-shadow:
    inset 0 1px 0 rgba(248, 231, 181, 0.22),
    inset 0 2px 12px rgba(56, 189, 248, 0.16),
    0 4px 16px rgba(2, 6, 23, 0.32);
}
@keyframes vd-vault-full-shimmer {
  0%, 100% { box-shadow: inset 0 1px 0 rgba(248, 231, 181, 0.24), inset 0 2px 14px rgba(52, 211, 153, 0.18), 0 4px 16px rgba(2, 6, 23, 0.32); }
  50% { box-shadow: inset 0 1px 0 rgba(248, 231, 181, 0.42), inset 0 2px 18px rgba(231, 201, 122, 0.24), 0 0 18px rgba(52, 211, 153, 0.24); }
}
.vd-vault-wall.is-full {
  animation: vd-vault-full-shimmer 3.4s ease-in-out infinite;
}
.vd-vault-crown {
  width: 18px; height: 11px; flex-shrink: 0; display: inline-block;
  color: var(--vd-gold); vertical-align: middle; margin-right: 4px;
  filter: drop-shadow(0 0 4px var(--vd-gold-glow));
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
.vd-vault-wall.is-bad { border-color: rgba(248, 113, 113, 0.68); border-top-color: var(--bad); }
.vd-vault-wall.is-repair-hover {
  border-color: rgba(45, 212, 191, 0.85);
  border-top-color: #34d399;
  box-shadow: 0 0 0 1.5px rgba(52, 211, 153, 0.55), 0 0 20px rgba(45, 212, 191, 0.38), inset 0 0 18px rgba(16, 185, 129, 0.22);
}
.vd-vault-wall-left { display: flex; align-items: center; gap: 9px; min-width: 0; flex: 1; }
.vd-vault-door-svg { width: 56px; height: 40px; flex-shrink: 0; display: block; filter: drop-shadow(0 0 6px rgba(52, 211, 153, 0.42)); }
.vd-vault-wall.is-warn .vd-vault-door-svg { filter: drop-shadow(0 0 6px rgba(251, 191, 36, 0.45)); }
.vd-vault-wall.is-bad .vd-vault-door-svg { filter: drop-shadow(0 0 7px rgba(248, 113, 113, 0.55)); }
.vd-vault-meta { display: flex; flex-direction: column; gap: 1px; min-width: 0; }
.vd-vault-title {
  display: inline-flex; align-items: center;
  font-size: 0.75rem; font-weight: 800; letter-spacing: 0.06em;
  color: var(--vd-gold-bright); text-transform: uppercase;
}
.vd-vault-wall.is-warn .vd-vault-title { color: var(--warn); }
.vd-vault-wall.is-bad .vd-vault-title { color: var(--bad); }
.vd-vault-sub { font-size: 0.64rem; color: var(--muted); }
.vd-vault-hp-box { display: flex; flex-direction: column; align-items: flex-end; gap: 3px; min-width: 132px; }
.vd-vault-hp-val { font-size: 0.72rem; font-weight: 800; color: var(--text); font-variant-numeric: tabular-nums; white-space: nowrap; }
.vd-vault-hp-box .vd-vault-bar { margin-top: 0; height: 5px; }
.vd-vault-segments {
  display: grid; grid-template-columns: repeat(10, minmax(0, 1fr));
  gap: 2.5px; width: 100%; height: 8px;
}
.vd-vseg {
  position: relative;
  border-radius: 2px; border: 1px solid var(--vd-gold-dim);
  background: rgba(11, 17, 32, 0.72);
  overflow: hidden;
  transition: opacity 0.2s ease, background-color 0.2s ease;
}
.vd-vseg.is-on {
  background: linear-gradient(180deg, #a7f3d0 0%, var(--ok) 48%, #047857 100%);
  border-color: rgba(231, 201, 122, 0.55);
  box-shadow: 0 0 6px rgba(52, 211, 153, 0.5), inset 0 1px 0 rgba(255, 255, 255, 0.45);
}
.vd-vault-wall.is-warn .vd-vseg.is-on {
  background: var(--warn); border-color: rgba(251, 191, 36, 0.85);
  box-shadow: 0 0 5px rgba(251, 191, 36, 0.45);
}
.vd-vault-wall.is-bad .vd-vseg.is-on {
  background: var(--bad); border-color: rgba(248, 113, 113, 0.9);
  box-shadow: 0 0 6px rgba(248, 113, 113, 0.55);
  animation: vd-vseg-crit 1s ease-in-out infinite;
}
@keyframes vd-vseg-crit {
  0%, 100% { opacity: 0.52; }
  50% { opacity: 1; }
}
/* Tactical Tool Dock (Quick Bar) */
.vd-tool-dock {
  display: flex; flex-direction: column; gap: 6px;
  padding: 8px 10px; border-radius: 12px;
  border: 1px solid var(--vd-glass-border);
  background: var(--vd-glass-dock-bg);
  -webkit-backdrop-filter: blur(8px);
  backdrop-filter: blur(8px);
  box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
  margin-bottom: 8px;
}
@supports not (backdrop-filter: blur(1px)) {
  .vd-tool-dock { background: var(--vd-glass-dock-solid); }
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
  display: flex; align-items: center; gap: 5px; flex: 1 0 auto; min-width: 0;
}
.vd-tool-btn {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 6px 4px; border-radius: 8px;
  font-family: inherit; font-size: 0.74rem; font-weight: 700;
  border: 1px solid var(--border); background: var(--panel); color: var(--text);
  cursor: pointer; white-space: nowrap; min-width: 0;
  transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease, transform 0.12s ease;
}
.vd-tool-top {
  display: inline-flex; align-items: center; gap: 3px; min-width: 0; line-height: 1.1;
}
.vd-tool-ico {
  display: inline-flex; align-items: center; justify-content: center;
  width: 14px; height: 14px; flex-shrink: 0;
  color: currentColor; opacity: 0.9;
  transition: transform 0.14s ease, filter 0.14s ease, opacity 0.14s ease;
}
.vd-tool-ico svg { width: 100%; height: 100%; display: block; }
.vd-tool-lbl { line-height: 1.1; min-width: 0; }
.vd-tool-btn:hover:not(:disabled) { border-color: var(--accent); }
.vd-tool-btn.is-repair:hover:not(:disabled) {
  border-color: var(--ok);
  box-shadow: 0 0 0 1px rgba(52, 211, 153, 0.35), inset 0 0 10px rgba(16, 185, 129, 0.12);
}
.vd-tool-btn:disabled { opacity: 0.42; cursor: not-allowed; filter: grayscale(0.45); }
.vd-tool-btn.is-active .vd-tool-ico,
.vd-tool-btn[aria-pressed="true"] .vd-tool-ico {
  opacity: 1; transform: scale(1.06);
  filter: drop-shadow(0 0 4px rgba(56, 189, 248, 0.78));
}
.vd-tool-btn.is-active.is-strike .vd-tool-ico { filter: drop-shadow(0 0 5px rgba(248, 113, 113, 0.85)); }
.vd-tool-btn.is-active.is-sentinel .vd-tool-ico { filter: drop-shadow(0 0 5px rgba(52, 211, 153, 0.85)); }
.vd-tool-btn.is-active.is-aegis .vd-tool-ico { filter: drop-shadow(0 0 5px rgba(45, 212, 191, 0.85)); }
.vd-tool-btn.is-active.is-railgun .vd-tool-ico { filter: drop-shadow(0 0 5px rgba(192, 132, 252, 0.88)); }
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
.vd-tool-btn.is-active.is-aegis {
  border-color: #2dd4bf;
  background: rgba(20, 184, 166, 0.2);
  color: #f0fdfa;
  box-shadow: 0 0 0 1px rgba(45, 212, 191, 0.5), inset 0 0 10px rgba(20, 184, 166, 0.14);
}
.vd-tool-btn.is-active.is-railgun {
  border-color: #c084fc;
  background: rgba(168, 85, 247, 0.22);
  color: #faf5ff;
  box-shadow: 0 0 0 1px rgba(192, 132, 252, 0.56), inset 0 0 12px rgba(168, 85, 247, 0.18);
}
.vd-tool-btn .vd-cost-pill {
  font-size: 0.62rem; font-weight: 800; color: var(--muted);
  padding: 1px 3px; border-radius: 999px; border: 1px solid var(--border);
  background: rgba(11, 17, 32, 0.55); font-variant-numeric: tabular-nums;
}
.vd-palette-exec {
  display: flex; align-items: center; gap: 6px; margin-left: auto;
}
.vd-palette-exec .btn { padding: 6px 8px; font-size: 0.76rem; white-space: nowrap; }
.vd-tool-hint {
  font-size: 0.68rem; color: var(--muted); line-height: 1.3; margin: 0;
}
.vd-preview-box {
  display: flex; flex-direction: column; gap: 4px;
  height: 60px;
  padding: 6px 9px; border-radius: 8px;
  border: 1px dashed rgba(148, 163, 184, 0.34);
  background: rgba(11, 17, 32, 0.52);
  font-size: 0.68rem; line-height: 1.3; color: var(--text);
}
.vd-preview-placeholder { margin: auto 0; color: var(--muted); }
.vd-preview-head {
  display: flex; flex: none; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 5px; font-weight: 700;
}
.vd-preview-badge {
  font-size: 0.58rem; font-weight: 800; letter-spacing: 0.03em;
  text-transform: uppercase; padding: 1px 6px; border-radius: 999px;
  border: 1px solid rgba(251, 191, 36, 0.42);
  background: rgba(251, 191, 36, 0.12); color: var(--warn);
}
.vd-preview-items {
  display: flex; flex-wrap: wrap; gap: 4px; align-items: center; align-content: start;
  min-height: 0; overflow-y: auto;
}
.vd-preview-chip {
  display: inline-flex; align-items: center; gap: 3px;
  padding: 1px 6px; border-radius: 999px;
  font-size: 0.64rem; font-weight: 700;
  border: 1px solid var(--border); background: var(--panel); color: var(--text);
}
.vd-preview-chip.is-ko {
  border-color: rgba(248, 113, 113, 0.55); background: rgba(239, 68, 68, 0.16); color: #fecaca;
}
.vd-preview-chip.is-deploy {
  border-color: rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.14); color: #bae6fd;
}
.vd-preview-chip.is-heal {
  border-color: rgba(52, 211, 153, 0.52); background: rgba(16, 185, 129, 0.16); color: #a7f3d0;
}
.vd-preview-chip.is-hover {
  border-style: dashed; border-color: rgba(251, 191, 36, 0.6); background: rgba(251, 191, 36, 0.12); color: #fde68a;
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
  display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr) minmax(0, 1fr);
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
.vd-deploy-fields { display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr); gap: 5px; }
.vd-hint { font-size: 0.68rem; color: var(--muted); line-height: 1.3; margin: 0; }
.vd-hint.warn { color: var(--warn); }
.vd-hint.ok { color: var(--ok); }
.vd-log {
  background: var(--vd-glass-bg);
  border: 1px solid var(--vd-glass-border);
  border-radius: 10px;
  -webkit-backdrop-filter: blur(8px);
  backdrop-filter: blur(8px);
  box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
  padding: 8px 10px; font-size: 0.74rem; color: var(--text); margin-top: 6px;
}
@supports not (backdrop-filter: blur(1px)) {
  .vd-log { background: var(--vd-glass-bg-solid); }
}
@keyframes vd-log-enter {
  0% { opacity: 0; transform: translateY(6px); }
  100% { opacity: 1; transform: translateY(0); }
}
.vd-log-item.is-fresh { animation: vd-log-enter 0.24s ease-out both; }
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
.vd-log-deploy { border-left-color: var(--accent); background: rgba(56, 189, 248, 0.08); }
.vd-log-def { border-left-color: var(--ok); background: rgba(16, 185, 129, 0.07); }
.vd-log-wave { border-left-color: var(--warn); background: rgba(245, 158, 11, 0.08); }
.vd-log-tag {
  flex-shrink: 0; font-size: 0.6rem; font-weight: 800; text-transform: uppercase;
  padding: 1px 5px; border-radius: 999px; border: 1px solid var(--border);
  background: var(--panel-soft); color: var(--muted); margin-top: 1px;
}
.vd-log-dmg .vd-log-tag { color: var(--bad); border-color: rgba(248, 113, 113, 0.45); }
.vd-log-atk .vd-log-tag { color: var(--accent); border-color: rgba(56, 189, 248, 0.45); }
.vd-log-deploy .vd-log-tag { color: var(--accent); border-color: rgba(56, 189, 248, 0.52); }
.vd-log-def .vd-log-tag { color: var(--ok); border-color: rgba(52, 211, 153, 0.45); }
.vd-log-wave .vd-log-tag { color: var(--warn); border-color: rgba(251, 191, 36, 0.45); }
.aq-promotion {
  color-scheme: light dark;
  --aq-text: light-dark(#172841, #e7eefb);
  --aq-muted: light-dark(#475973, #aabbd3);
  --aq-surface: light-dark(#f0f5fc, #111a2e);
  --aq-tile: light-dark(#f8fbff, #17263d);
  --aq-accent: light-dark(#14638d, #7dd3fc);
  --aq-accent-bg: light-dark(#dff2ff, #143550);
  --aq-ok: light-dark(#086449, #a7f3d0);
  --aq-ok-bg: light-dark(#d8f5e9, #123b36);
  --aq-warn: light-dark(#8b4a05, #fcd888);
  --aq-warn-bg: light-dark(#fff1d2, #402d19);
  --aq-critical: light-dark(#a11943, #fda4b7);
  --aq-critical-bg: light-dark(#ffe4eb, #471e31);
  background: var(--aq-surface); border-color: var(--vd-glass-border); color: var(--aq-text);
}
html:is([data-ci-theme="light"], .light) .aq-promotion { color-scheme: light; }
html:is([data-ci-theme="dark"], .dark) .aq-promotion { color-scheme: dark; }
.aq-promotion > .promo-head h2 { color: var(--aq-text); }
.aq-promotion > .promo-head .brand-sub, .aq-promotion > .grid .kpi-lbl { color: var(--aq-muted); }
.aq-promotion > .promo-head .badge-info {
  color: var(--aq-accent); background: var(--aq-accent-bg); border-color: var(--aq-accent);
}
.aq-promotion > .grid .kpi { background: var(--aq-tile); }
.aq-form { max-width: 760px; margin-inline: auto; }
.aq-header, .aq-question {
  padding: clamp(10px, 2vw, 18px); border: 1px solid var(--vd-glass-border); border-radius: 13px;
  background: var(--vd-glass-bg); box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
}
.aq-header {
  border-top-color: var(--aq-accent);
  background: radial-gradient(ellipse at top, var(--aq-accent-bg), transparent 85%), var(--vd-glass-bg);
}
.aq-promotion .aq-header h3 { margin: 0 0 10px; color: var(--aq-text); font-size: 1.08rem; }
.aq-hud { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.aq-stat {
  display: grid; align-content: start; gap: 4px; min-height: 68px; padding: 8px 9px;
  border: 1px solid var(--vd-glass-border); border-radius: 9px; background: var(--aq-tile);
}
.aq-stat-label { font-size: 0.74rem; font-weight: 700; color: var(--aq-muted); }
.aq-stat strong { font-size: 1.05rem; line-height: 1.1; font-variant-numeric: tabular-nums; }
.aq-clock { --aq-clock-ink: var(--aq-accent); --aq-clock-bg: var(--aq-accent-bg); }
.aq-clock[data-time="warning"] { --aq-clock-ink: var(--aq-warn); --aq-clock-bg: var(--aq-warn-bg); }
.aq-clock[data-time="critical"] { --aq-clock-ink: var(--aq-critical); --aq-clock-bg: var(--aq-critical-bg); }
.aq-clock {
  background: var(--aq-clock-bg); border-color: var(--aq-clock-ink); color: var(--aq-clock-ink);
}
.aq-clock .aq-stat-label { color: inherit; }
.aq-time-bar {
  appearance: none; display: block; width: 100%; height: 4px; margin: 0;
  border: 0; border-radius: 999px; overflow: hidden; background: var(--aq-tile);
}
.aq-time-bar::-webkit-progress-bar { background: var(--aq-tile); }
.aq-time-bar::-webkit-progress-value { background: var(--aq-clock-ink); border-radius: 999px; }
.aq-time-bar::-moz-progress-bar { background: var(--aq-clock-ink); border-radius: 999px; }
.aq-progress { display: grid; gap: 6px; margin-top: 10px; }
.aq-progress output { font-size: 0.82rem; font-weight: 750; font-variant-numeric: tabular-nums; }
.aq-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.aq-chip {
  display: inline-flex; justify-content: center; align-items: center; gap: 4px;
  min-height: 44px; min-width: 46px; padding: 0 7px; border-radius: 8px;
  border: 1px dashed var(--vd-glass-border); background: var(--aq-tile);
  color: var(--aq-text); font: inherit; font-size: 0.8rem; font-weight: 800; cursor: pointer;
}
.aq-chip-mark { display: inline-block; width: 1em; text-align: center; color: var(--aq-muted); }
.aq-chip[data-answered="true"] { border: 1px solid var(--aq-ok); background: var(--aq-ok-bg); color: var(--aq-ok); }
.aq-chip[data-answered="true"] .aq-chip-mark { color: inherit; }
.aq-feedback {
  display: flex; align-items: center; height: 38px; margin: 6px 0 0; padding: 0 7px;
  border: 1px solid transparent; border-radius: 7px; font-size: 0.76rem; line-height: 1.2;
}
.aq-form[data-incomplete="true"] .aq-feedback,
.aq-chip[data-missing="true"] { color: var(--aq-warn); border-color: var(--aq-warn); background: var(--aq-warn-bg); }
.aq-questions { display: grid; gap: 10px; margin-block: 10px; }
.aq-question { min-width: 0; scroll-margin-block-start: 14px; }
.aq-question[data-missing="true"] {
  border-color: var(--aq-warn); box-shadow: inset 3px 0 0 var(--aq-warn), var(--vd-glass-shadow);
}
.aq-question h4 {
  margin: 0 0 5px; color: var(--aq-accent); font-size: 0.78rem; letter-spacing: 0.045em;
}
.aq-question h4:focus-visible, .aq-chip:focus-visible, .aq-submit:focus-visible {
  outline: 2px solid var(--aq-accent); outline-offset: 2px;
}
.aq-prompt {
  margin: 0 0 11px; font-size: 0.94rem; line-height: 1.5; font-weight: 650;
  font-variant-numeric: tabular-nums; overflow-wrap: anywhere;
}
.aq-options { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.aq-option {
  display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: center; gap: 9px;
  min-height: 44px; padding: 6px 9px; border-radius: 8px; border: 1px solid var(--vd-glass-border);
  background: var(--aq-tile); color: var(--aq-text); cursor: pointer;
  font-size: 0.86rem; line-height: 1.35; overflow-wrap: anywhere;
}
.aq-option input { margin: 0; accent-color: var(--aq-accent); }
.aq-option strong { margin-inline-end: 4px; color: var(--aq-muted); }
.aq-option:has(:checked) { border-color: var(--aq-accent); background: var(--aq-accent-bg); }
.aq-option:has(:focus-visible) { outline: 2px solid var(--aq-accent); outline-offset: -3px; }
@media (hover: hover) {
  .aq-chip:hover, .aq-option:hover { border-color: var(--aq-accent); }
}
.aq-submit.btn {
  min-height: 44px; background: var(--aq-tile); color: var(--aq-text); border-color: var(--aq-accent);
  transition: none;
}
.aq-submit.btn:hover:not(:disabled) { background: var(--aq-accent-bg); color: var(--aq-accent); border-color: var(--aq-accent); }
.aq-form[data-ready="true"] .aq-submit:not(:disabled) {
  background: var(--aq-ok-bg); border-color: var(--aq-ok); color: var(--aq-ok);
  box-shadow: inset 0 0 0 1px var(--aq-ok);
}
@media (max-width: 600px) {
  .aq-promotion > .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
  .aq-promotion > .grid .kpi { padding: 7px 8px; }
  .aq-promotion > .grid .kpi-val { font-size: 0.9rem; }
  .aq-options { grid-template-columns: minmax(0, 1fr); }
  .aq-submit.btn { width: 100%; justify-content: center; }
}
.rv-promotion {
  color-scheme: light dark;
  --rv-text: light-dark(#14243b, #e2e8f0);
  --rv-muted: light-dark(#465871, #a4b5cd);
  --rv-tile: light-dark(#f8fbff, #17263d);
  --rv-empty: light-dark(#e5edf6, #111c2f);
  --rv-done-bg: light-dark(#e1e9ef, #131f2c);
  --rv-ok: light-dark(#064e3b, #a7f3d0);
  --rv-ok-bg: light-dark(#ccf7e8, #123b36);
  --rv-ok-line: light-dark(#087b64, #4ee4be);
  --rv-bad: light-dark(#861d35, #fecaca);
  --rv-bad-bg: light-dark(#ffe0e5, #492232);
  --rv-bad-line: light-dark(#b8254a, #fb7185);
  --rv-next: light-dark(#103d65, #c7f1ff);
  --rv-next-bg: light-dark(#d9effe, #123450);
  --rv-next-line: light-dark(#126996, #57c7ee);
  background: light-dark(#f0f5fc, var(--panel));
  border-color: var(--vd-glass-border);
}
html:is([data-ci-theme="light"], .light) .rv-promotion { color-scheme: light; }
html:is([data-ci-theme="dark"], .dark) .rv-promotion { color-scheme: dark; }
.rv-promotion > .promo-head h2 { color: var(--rv-text); }
.rv-promotion > .promo-head .brand-sub, .rv-promotion > .grid .kpi-lbl { color: var(--rv-muted); }
.rv-promotion > .promo-head .badge-info {
  color: var(--rv-next); background: var(--rv-next-bg); border-color: var(--rv-next-line);
}
.rv-promotion > .grid .kpi { background: var(--rv-tile); color: var(--rv-text); }
@media (max-width: 600px) {
  .rv-promotion > .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
  .rv-promotion > .grid .kpi { padding: 7px 8px; }
  .rv-promotion > .grid .kpi-val { font-size: 0.9rem; }
}
.rv-panel {
  max-width: 560px; margin-inline: auto; padding: clamp(8px, 2vw, 18px);
  border: 1px solid var(--vd-glass-border); border-top-color: var(--rv-next-line);
  border-radius: 14px; color: var(--rv-text);
  background: radial-gradient(ellipse at top, var(--rv-next-bg), transparent 70%), var(--vd-glass-bg);
  box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
}
.rv-panel:focus { outline: none; }
.rv-panel:focus-visible { outline: 2px solid var(--rv-next-line); outline-offset: 2px; }
.rv-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; }
.rv-panel .rv-heading h3 { color: var(--rv-text); margin: 0; font-size: 1rem; }
.rv-panel .timer-pill {
  background: var(--rv-next-bg); color: var(--rv-next); border-color: var(--rv-next-line);
  white-space: nowrap; justify-content: center; font-variant-numeric: tabular-nums;
}
.rv-panel .timer-pill.urgent {
  background: var(--rv-bad-bg); color: var(--rv-bad); border-color: var(--rv-bad-line);
}
.rv-guide { margin: 6px 0 10px; color: var(--rv-muted); font-size: 0.78rem; line-height: 1.45; }
.rv-hud { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.rv-stat {
  display: flex; flex-direction: column; justify-content: center; gap: 3px;
  min-height: 64px; padding: 6px 9px; border-radius: 9px;
  border: 1px solid var(--vd-glass-border); background: var(--rv-empty);
}
.rv-stat-label { color: var(--rv-muted); font-size: 0.72rem; font-weight: 700; }
.rv-stat strong { font-size: 1.1rem; line-height: 1; font-variant-numeric: tabular-nums; }
.rv-stat-next { background: var(--rv-next-bg); border-color: var(--rv-next-line); color: var(--rv-next); }
.rv-stat-next .rv-stat-label { color: inherit; }
.rv-stat-next strong { font-size: 1.8rem; }
.rv-stat-errors strong { color: var(--rv-bad); }
.rv-progress {
  appearance: none; display: block; width: 100%; height: 5px; margin-top: 3px;
  border: 0; border-radius: 999px; overflow: hidden; background: var(--rv-tile);
}
.rv-progress::-webkit-progress-bar { background: var(--rv-tile); }
.rv-progress::-webkit-progress-value { background: var(--rv-ok-line); border-radius: 999px; }
.rv-progress::-moz-progress-bar { background: var(--rv-ok-line); border-radius: 999px; }
.rv-grid { display: grid; gap: clamp(4px, 1.2vw, 8px); }
.rv-cell {
  position: relative; display: grid; place-content: center; min-width: 0;
  height: clamp(48px, 10vw, 64px); min-height: 44px; padding: 0 1px;
  border-radius: 8px; border: 1px solid var(--vd-glass-border);
  background: var(--rv-tile); color: var(--rv-text); cursor: pointer;
  font: inherit; font-size: 1.18rem; font-weight: 800; line-height: 1;
  font-variant-numeric: tabular-nums; touch-action: manipulation;
}
.rv-grid-moving .rv-cell { font-size: clamp(0.64rem, 2.8vw, 0.86rem); }
.rv-empty { background: var(--rv-empty); color: var(--rv-muted); }
.rv-target {
  background: var(--rv-ok-bg); border-color: var(--rv-ok-line); color: var(--rv-ok);
  box-shadow: inset 0 0 0 1px var(--rv-ok-line), 0 0 12px var(--rv-ok-bg);
}
.rv-anomaly { background: var(--rv-bad-bg); border-color: var(--rv-bad-line); color: var(--rv-bad); }
.rv-cell:disabled { cursor: not-allowed; }
.rv-cell:disabled:not(.rv-done) { opacity: 0.65; }
.rv-done { background: var(--rv-done-bg); color: var(--rv-muted); border-style: dashed; font-size: 0.94rem; }
.rv-check { position: absolute; inset: 4px 4px auto auto; font-size: 0.7rem; color: var(--rv-ok); }
.rv-cell:focus-visible { outline: 2px solid var(--rv-next-line); outline-offset: -4px; }
@media (hover: hover) {
  .rv-cell:hover:not(:disabled) { outline: 1px solid var(--rv-next-line); outline-offset: -2px; }
  .rv-cell:focus-visible:hover { outline-width: 2px; outline-offset: -4px; }
}
.rv-grid[aria-busy="true"] .rv-cell:not(:disabled) { cursor: progress; }
.rv-feedback {
  display: flex; align-items: center; height: 38px; margin: 8px 0; padding: 0 8px;
  border: 1px solid transparent; border-radius: 7px; font-size: 0.74rem;
  font-weight: 700; line-height: 1.2; overflow-wrap: anywhere; color: var(--rv-muted);
}
.rv-feedback[data-kind="hit"] { background: var(--rv-ok-bg); color: var(--rv-ok); }
.rv-feedback[data-kind="miss"] { background: var(--rv-bad-bg); color: var(--rv-bad); }
.rv-cell.is-hit { color: var(--rv-ok); animation: rv-hit 360ms ease-out; }
.rv-target.is-next { animation: rv-hit 360ms ease-out; }
.rv-cell.is-hit .rv-check { animation: rv-check-in 240ms ease-out; }
.rv-cell.is-miss { animation: rv-miss 280ms ease-out; }
@keyframes rv-hit {
  0%, 30% { background: var(--rv-ok-bg); box-shadow: inset 0 0 0 2px var(--rv-ok-line); }
}
@keyframes rv-check-in {
  from { opacity: 0; transform: scale(0.65); }
}
@keyframes rv-miss {
  0%, 45% { background: var(--rv-bad-bg); box-shadow: inset 0 0 0 2px var(--rv-bad-line); }
  18% { transform: translateX(-2px); }
  36% { transform: translateX(2px); }
  58% { transform: translateX(-1px); }
}
@media (prefers-reduced-motion: reduce) {
  .rv-cell.is-hit, .rv-cell.is-hit .rv-check, .rv-target.is-next, .rv-cell.is-miss { animation: none; }
  .rv-cell.is-hit { box-shadow: inset 0 0 0 2px var(--rv-ok-line); }
  .rv-cell.is-miss { box-shadow: inset 0 0 0 2px var(--rv-bad-line); }
}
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
@media (min-width: 1200px) {
  .vd-cell { min-height: 86px; }
  .vd-sprite-wrap { width: 48px; height: 48px; }
  .vd-sprite-svg { width: 46px; height: 46px; }
}
@media (max-width: 960px) {
  .vd-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .vd-controls { grid-template-columns: minmax(0, 1fr) minmax(0, 1.6fr); }
  .vd-tool-btn { flex-direction: column; justify-content: center; }
}
@media (max-width: 768px) {
  .dbg-quick-grid, .dbg-advanced-grid { grid-template-columns: 1fr; }
  .vd-controls, .vd-guide-grid { grid-template-columns: 1fr; }
}
@media (max-width: 640px) {
  .wrap { padding: 10px 8px 44px; }
  .topbar { padding: 10px 12px; margin-bottom: 12px; }
  .card { padding: 12px; }
  .vd-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; margin-bottom: 5px; }
  .vd-kpi-grid .kpi {
    padding: 4px 7px; display: flex; align-items: center;
    justify-content: space-between; gap: 4px;
  }
  .vd-kpi-grid .kpi-lbl { font-size: 0.58rem; }
  .vd-kpi-grid .kpi-val { font-size: 0.82rem; margin-top: 0; }
  .vd-kpi-grid .vd-vault-bar { display: none; }
  .vd-board-wrap { padding: 6px 6px 7px; }
  .vd-lane-head, .vd-grid, .vd-conduit-bridge { column-gap: 6px; }
  .vd-lane-lbl { padding: 4px 5px; font-size: 0.68rem; gap: 3px; }
  .vd-portal-svg { width: 18px; height: 11px; }
  .vd-cell { min-height: 70px; padding: 3px; }
  .vd-cell-empty { min-height: 54px; }
  .vd-cell-deploy-valid {
    box-shadow: inset 0 0 0 1.5px rgba(56, 189, 248, 0.55), inset 0 0 18px rgba(56, 189, 248, 0.14);
  }
  .vd-unit-card { min-width: 54px; padding: 2px 4px 3px; }
  .vd-sprite-wrap { width: 34px; height: 34px; }
  .vd-sprite-svg { width: 32px; height: 32px; }
  .vd-contact-shadow { width: 26px; height: 6px; }
  .vd-unit-list.is-multi .vd-sprite-wrap { width: 28px; height: 28px; }
  .vd-unit-list.is-multi .vd-sprite-svg { width: 26px; height: 26px; }
  .vd-unit-meta { font-size: 0.54rem; gap: 2px; }
  .vd-role-pill { font-size: 0.5rem; padding: 1px 3px; }
  .vd-cell-pos { font-size: 0.5rem; }
  .vd-strike-badge { font-size: 0.5rem; padding: 1px 4px; }
  .vd-vault-wall { padding: 5px 8px; gap: 6px; }
  .vd-vault-door-svg { width: 42px; height: 30px; }
  .vd-vault-title { font-size: 0.68rem; }
  .vd-vault-hp-box { min-width: 96px; }
  .vd-tool-dock {
    position: sticky; bottom: 0; z-index: 25;
    background: var(--vd-glass-dock-bg);
    -webkit-backdrop-filter: blur(8px);
    backdrop-filter: blur(8px);
    box-shadow: 0 -6px 18px rgba(2, 6, 23, 0.42), inset 0 1px 0 var(--vd-glass-hi);
    border-radius: 12px 12px 0 0;
    margin-bottom: 8px;
  }
  @supports not (backdrop-filter: blur(1px)) {
    .vd-tool-dock { background: var(--vd-glass-dock-solid); }
  }
  .vd-palette-row { flex-direction: column; align-items: stretch; }
  .vd-tool-group { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
  .vd-tool-btn { gap: 3px; padding: 5px 3px; font-size: 0.67rem; min-height: 44px; text-align: center; overflow: hidden; }
  .vd-tool-top { justify-content: center; gap: 3px; max-width: 100%; }
  .vd-tool-ico { width: 13px; height: 13px; }
  .vd-tool-btn .vd-cost-pill { font-size: 0.58rem; padding: 1px 4px; line-height: 1.05; }
  .vd-cam-bar { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; }
  .vd-cam-group { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 3px; min-width: 0; }
  .vd-cam-group.vd-zoom-group { grid-column: 1 / -1; }
  .vd-cam-btn { min-height: 40px; min-width: 0; padding: 4px 2px; font-size: 0.64rem; white-space: nowrap; justify-content: center; }
  .vd-palette-exec { margin-left: 0; width: 100%; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 5px; }
  .vd-palette-exec .btn { min-height: 44px; padding: 6px 8px; }
  .vd-palette-exec #btn-vd-submit { grid-column: 1 / -1; }
  .vd-preview-box { height: 78px; }
  .vd-deploy-fields { grid-template-columns: 1fr; }
  .vd-queue { justify-content: flex-start; width: 100%; }
  .vd-strike-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .dbg-target-row, .dbg-preset-grid, .dbg-custom-grid { grid-template-columns: 1fr; }
  .dbg-inline-form { flex-direction: column; }
}
@media (max-width: 440px) {
  .vd-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; }
  .vd-kpi-grid .kpi { padding: 4px 6px; }
  .vd-kpi-grid .kpi-val { font-size: 0.78rem; }
  .vd-lane-head, .vd-grid, .vd-conduit-bridge { column-gap: 4px; }
  .vd-lane-lbl { padding: 4px 3px; font-size: 0.64rem; justify-content: center; }
  .vd-lane-threat { display: none; }
  .vd-cell { min-height: 64px; padding: 2px; border-left-width: 1.5px; border-right-width: 1.5px; }
  .vd-cell-empty { min-height: 48px; }
  .vd-unit-card { min-width: 44px; padding: 2px 3px; }
  .vd-sprite-wrap { width: 28px; height: 28px; }
  .vd-sprite-svg { width: 26px; height: 26px; }
  .vd-contact-shadow { width: 22px; height: 5px; }
  .vd-unit-meta { font-size: 0.5rem; flex-direction: column; gap: 1px; }
  .vd-queued-preview { min-width: 44px; font-size: 0.5rem; padding: 2px; }
  .vd-queued-preview .vd-sprite-svg { width: 24px; height: 24px; }
  .vd-hover-ghost .vd-sprite-svg { width: 26px; height: 26px; }
  .vd-vault-sub { display: none; }
  .vd-vault-hp-box { min-width: 84px; }
  .vd-vault-segments { height: 6px; gap: 1px; }
  .vd-flow-bar { gap: 4px; }
  .vd-flow-pill, .vd-mode-pill { font-size: 0.58rem; padding: 2px 5px; }
  .vd-strike-btn { padding: 6px 3px; font-size: 0.7rem; }
  .vd-phase-banner { font-size: 0.58rem; padding: 2px 9px; top: 44px; }
  .vd-corner-orn { width: 14px; height: 14px; }
  .vd-cinema-banner { padding: 8px 14px; min-width: 170px; }
  .vd-cinema-title { font-size: 0.78rem; letter-spacing: 0.1em; }
  .vd-cinema-sub { font-size: 0.56rem; letter-spacing: 0.06em; }
}
@media (prefers-reduced-motion: reduce) {
  .vd-scanline { display: none !important; animation: none !important; }
  .vd-ambient-intruder .vd-sprite-wrap,
  .vd-ambient-breaker .vd-sprite-wrap,
  .vd-ambient-juggernaut .vd-sprite-wrap,
  .vd-ambient-sentinel .vd-sprite-wrap,
  .vd-ambient-barrier .vd-sprite-wrap,
  .vd-ambient-aegis .vd-sprite-wrap,
  .vd-ambient-railgun .vd-sprite-wrap,
  .vd-enemy-core-pulse,
  .vd-reactor-ring-outer,
  .vd-reactor-ring-inner,
  .vd-railgun-coil,
  .vd-aegis-shield,
  .vd-aegis-hex-aura,
  .vd-juggernaut-aura,
  .vd-sentinel-radar,
  .vd-barrier-arc,
  .vd-portal-pulse,
  .vd-vault-core-glow,
  .vd-vault-wall.is-full,
  .vd-board-wrap.vd-shake-sm,
  .vd-board-wrap.vd-shake-md,
  .vd-kpi-hp.is-hp-drop,
  .vd-kpi-hp.is-hp-heal,
  .vd-kpi-ap.is-ap-pop .kpi-val,
  .vd-ap-pips.is-ap-pop .vd-ap-pip,
  .vd-log-item.is-fresh,
  .vd-lock-ring,
  .vd-unit-card.is-near-vault::after,
  .vd-unit-card.is-low-hp,
  .vd-vseg,
  .vd-phase-banner,
  .vd-stage-clear-banner,
  .vd-cinema-banner,
  .vd-cell-deploy-valid,
  .vd-threat-arrow,
  .vd-fx-hit,
  .vd-fx-hitstop,
  .vd-fx-recoil,
  .vd-fx-advance,
  .vd-fx-lunge,
  .vd-fx-spawn,
  .vd-fx-deploy,
  .vd-fx-beam,
  .vd-fx-beam.is-railgun,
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
  .vd-pbr-bg-canvas { opacity: 0.88; }
  .vd-pbr-fx-canvas { opacity: 0.92; }
}
@media (prefers-color-scheme: light) {
  :root {
    --vd-gold: #9a7228;
    --vd-gold-bright: #7c5818;
    --vd-gold-dim: rgba(154, 114, 40, 0.44);
    --vd-gold-soft: rgba(154, 114, 40, 0.14);
    --vd-gold-glow: rgba(154, 114, 40, 0.22);
    --vd-bezel-bg: linear-gradient(180deg, rgba(226, 232, 240, 0.96) 0%, rgba(203, 213, 225, 0.98) 100%);
    --vd-corridor-spot: rgba(154, 114, 40, 0.08);
    --vd-tile-mesh: rgba(154, 114, 40, 0.06);
    --vd-vault-surface: linear-gradient(90deg, rgba(16, 185, 129, 0.2) 0%, rgba(154, 114, 40, 0.14) 28%, rgba(14, 165, 233, 0.2) 50%, rgba(154, 114, 40, 0.14) 72%, rgba(16, 185, 129, 0.2) 100%);
    --vd-glass-bg: rgba(248, 250, 252, 0.86);
    --vd-glass-bg-solid: rgba(248, 250, 252, 0.97);
    --vd-glass-dock-bg: rgba(241, 245, 249, 0.90);
    --vd-glass-dock-solid: rgba(241, 245, 249, 0.98);
    --vd-glass-border: rgba(71, 85, 105, 0.36);
    --vd-glass-hi: rgba(255, 255, 255, 0.85);
    --vd-glass-shadow: 0 6px 18px rgba(15, 23, 42, 0.12);
  }
  .vd-kpi-grid .kpi {
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.94) 0%, var(--vd-glass-bg) 100%);
    border-color: var(--vd-glass-border);
    border-top-color: var(--vd-gold);
    color: #0f172a;
    box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
  }
  .vd-kpi-grid .kpi-lbl { color: #334155; }
  .vd-kpi-grid .kpi-val { color: #0f172a; }
  .vd-guide,
  .vd-adv-controls {
    background: rgba(248, 250, 252, 0.9);
    border-color: var(--vd-glass-border);
    color: #0f172a;
  }
  .vd-guide > summary,
  .vd-adv-controls > summary,
  .vd-adv-controls[open] > summary { color: #0f172a; }
  .vd-board-wrap.has-pbr-bg .vd-cell { background-color: rgba(248, 250, 252, 0.18); }
  .vd-lane-lbl {
    background: linear-gradient(180deg, rgba(220, 38, 38, 0.22) 0%, rgba(248, 250, 252, 0.92) 100%);
    border-color: rgba(185, 28, 28, 0.44);
    border-top-color: rgba(185, 28, 28, 0.78);
    color: #0f172a;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.75), inset 0 6px 14px -8px rgba(220, 38, 38, 0.36);
  }
  .vd-lane-threat {
    background: rgba(255, 255, 255, 0.92);
    color: #334155;
    border-color: rgba(71, 85, 105, 0.36);
  }
  .vd-lane-threat.is-alert {
    color: #b91c1c;
    background: rgba(254, 226, 226, 0.96);
    border-color: rgba(185, 28, 28, 0.56);
  }
  .vd-flow-pill,
  .vd-mode-pill,
  .vd-sfx-btn {
    background: rgba(255, 255, 255, 0.92);
    color: #0f172a;
    border-color: rgba(71, 85, 105, 0.36);
  }
  .vd-flow-pill.spawn { color: #b91c1c; border-color: rgba(185, 28, 28, 0.5); }
  .vd-flow-pill.vault { color: #047857; border-color: rgba(5, 150, 105, 0.5); }
  .vd-sfx-btn.is-on { background: rgba(209, 250, 229, 0.96); color: #047857; border-color: rgba(5, 150, 105, 0.58); }
  .vd-view-toggle [aria-pressed="true"] {
    background: rgba(254, 243, 199, 0.96);
    border-color: var(--vd-gold);
    color: #5c4010;
  }
  .vd-mode-pill.is-strike { color: #b91c1c; background: rgba(254, 226, 226, 0.95); }
  .vd-mode-pill.is-sentinel { color: #047857; background: rgba(209, 250, 229, 0.95); }
  .vd-mode-pill.is-barrier { color: #0369a1; background: rgba(224, 242, 254, 0.95); }
  .vd-mode-pill.is-aegis { color: #0f766e; background: rgba(204, 251, 241, 0.95); }
  .vd-mode-pill.is-railgun { color: #6b21a8; background: rgba(243, 232, 255, 0.95); }
  .vd-vault-wall {
    background:
      repeating-linear-gradient(90deg, rgba(154, 114, 40, 0.06) 0 12px, transparent 12px 24px),
      var(--vd-vault-surface),
      rgba(248, 250, 252, 0.94);
    border-color: rgba(154, 114, 40, 0.54);
    border-top-color: var(--vd-gold);
  }
  .vd-vault-title { color: #7c5818; }
  .vd-vault-sub { color: #334155; }
  .vd-vault-hp-val { color: #0f172a; }
  .vd-cell-pos { color: #1e293b; opacity: 0.72; }
  .vd-unit-hp-txt { color: #f8fafc; }
  .vd-tool-dock {
    background: var(--vd-glass-dock-bg);
    border-color: var(--vd-glass-border);
    box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
    color: #0f172a;
  }
  .vd-ap-bar { color: #0f172a; }
  .vd-q-chip { background: rgba(224, 242, 254, 0.94); color: #0c4a6e; border-color: rgba(2, 132, 199, 0.45); }
  .vd-tool-btn {
    background: rgba(255, 255, 255, 0.94);
    color: #0f172a;
    border-color: rgba(71, 85, 105, 0.36);
  }
  .vd-tool-btn:hover:not(:disabled) { background: #ffffff; border-color: #0284c7; color: #0f172a; }
  .vd-tool-btn .vd-cost-pill { background: rgba(226, 232, 240, 0.94); color: #334155; border-color: rgba(71, 85, 105, 0.3); }
  .vd-tool-btn.is-active { background: rgba(224, 242, 254, 0.98); color: #0c4a6e; border-color: #0284c7; }
  .vd-tool-btn.is-active.is-strike { background: rgba(254, 226, 226, 0.98); color: #7f1d1d; border-color: #dc2626; }
  .vd-tool-btn.is-active.is-sentinel { background: rgba(209, 250, 229, 0.98); color: #064e3b; border-color: #059669; }
  .vd-tool-btn.is-active.is-aegis { background: rgba(204, 251, 241, 0.98); color: #134e4a; border-color: #0d9488; }
  .vd-tool-btn.is-active.is-railgun { background: rgba(243, 232, 255, 0.98); color: #581c87; border-color: #9333ea; }
  .vd-tool-btn.is-repair:hover:not(:disabled) { border-color: #059669; color: #065f46; }
  .vd-tool-hint { color: #334155; }
  .vd-log {
    background: var(--vd-glass-bg);
    border-color: var(--vd-glass-border);
    color: #0f172a;
    box-shadow: inset 0 1px 0 var(--vd-glass-hi), var(--vd-glass-shadow);
  }
  .vd-log-item {
    background: rgba(255, 255, 255, 0.92);
    border-color: rgba(71, 85, 105, 0.26);
    color: #0f172a;
  }
  .vd-log-dmg { background: rgba(254, 226, 226, 0.9); }
  .vd-log-atk { background: rgba(224, 242, 254, 0.9); }
  .vd-log-deploy { background: rgba(224, 242, 254, 0.94); }
  .vd-log-def { background: rgba(209, 250, 229, 0.9); }
  .vd-log-wave { background: rgba(254, 243, 199, 0.9); }
  .vd-log-tag { background: rgba(241, 245, 249, 0.96); color: #334155; border-color: rgba(71, 85, 105, 0.34); }
  .vd-log-dmg .vd-log-tag { color: #b91c1c; border-color: rgba(185, 28, 28, 0.45); background: rgba(254, 226, 226, 0.92); }
  .vd-log-atk .vd-log-tag,
  .vd-log-deploy .vd-log-tag { color: #0369a1; border-color: rgba(2, 132, 199, 0.45); background: rgba(224, 242, 254, 0.94); }
  .vd-log-def .vd-log-tag { color: #047857; border-color: rgba(5, 150, 105, 0.48); background: rgba(209, 250, 229, 0.94); }
  .vd-log-wave .vd-log-tag { color: #92400e; border-color: rgba(217, 119, 6, 0.48); background: rgba(254, 243, 199, 0.94); }
  .vd-log .badge-info { color: #0369a1; border-color: rgba(2, 132, 199, 0.48); background: rgba(224, 242, 254, 0.94); }
  .vd-palette-exec .btn:not(.btn-primary) {
    background: rgba(255, 255, 255, 0.94);
    color: #0f172a;
    border-color: rgba(71, 85, 105, 0.38);
  }
  .vd-palette-exec .btn:not(.btn-primary):disabled {
    background: rgba(226, 232, 240, 0.9);
    color: #64748b;
    border-color: rgba(100, 116, 139, 0.32);
    opacity: 0.72;
  }
  .vd-cam-btn {
    background: rgba(241, 245, 249, 0.94);
    color: #1e293b;
    border-color: rgba(100, 116, 139, 0.4);
  }
  .vd-cam-btn.is-active,
  .vd-cam-btn[aria-pressed="true"] {
    background: rgba(154, 114, 40, 0.18);
    color: #7c5818;
    border-color: var(--vd-gold);
  }
  .vd-preview-box {
    background: rgba(241, 245, 249, 0.92);
    border-color: rgba(71, 85, 105, 0.38);
    color: #0f172a;
  }
  .vd-preview-placeholder { color: #475569; }
  .vd-preview-badge { color: #92400e; }
  .vd-preview-chip {
    background: rgba(255, 255, 255, 0.94);
    color: #0f172a;
    border-color: rgba(71, 85, 105, 0.3);
  }
  .vd-preview-chip.is-ko { color: #b91c1c; background: rgba(254, 226, 226, 0.95); border-color: rgba(220, 38, 38, 0.5); }
  .vd-preview-chip.is-deploy { color: #0369a1; background: rgba(224, 242, 254, 0.95); border-color: rgba(2, 132, 199, 0.5); }
  .vd-preview-chip.is-heal { color: #047857; background: rgba(209, 250, 229, 0.95); border-color: rgba(5, 150, 105, 0.5); }
  .vd-preview-chip.is-hover { color: #92400e; background: rgba(254, 243, 199, 0.95); border-color: rgba(217, 119, 6, 0.5); }
}
html[data-ci-theme="light"],
html.light {
  color-scheme: light;
  --vd-gold: #9a7228;
  --vd-gold-bright: #7c5818;
  --vd-gold-dim: rgba(154, 114, 40, 0.44);
  --vd-gold-soft: rgba(154, 114, 40, 0.14);
  --vd-gold-glow: rgba(154, 114, 40, 0.22);
  --vd-glass-bg: rgba(248, 250, 252, 0.86);
  --vd-glass-bg-solid: rgba(248, 250, 252, 0.97);
  --vd-glass-dock-bg: rgba(241, 245, 249, 0.90);
  --vd-glass-dock-solid: rgba(241, 245, 249, 0.98);
  --vd-glass-border: rgba(71, 85, 105, 0.36);
  --vd-glass-hi: rgba(255, 255, 255, 0.85);
  --vd-glass-shadow: 0 6px 18px rgba(15, 23, 42, 0.12);
}
html[data-ci-theme="light"] .vd-kpi-grid .kpi,
html.light .vd-kpi-grid .kpi {
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.94) 0%, var(--vd-glass-bg) 100%);
  border-color: var(--vd-glass-border);
  border-top-color: var(--vd-gold);
  color: #0f172a;
}
html[data-ci-theme="light"] .vd-tool-dock,
html.light .vd-tool-dock,
html[data-ci-theme="light"] .vd-log,
html.light .vd-log {
  background: var(--vd-glass-bg);
  border-color: var(--vd-glass-border);
  color: #0f172a;
}
html[data-ci-theme="light"] .vd-kpi-grid .kpi-lbl,
html.light .vd-kpi-grid .kpi-lbl,
html[data-ci-theme="light"] .vd-tool-hint,
html.light .vd-tool-hint { color: #334155; }
html[data-ci-theme="light"] .vd-kpi-grid .kpi-val,
html.light .vd-kpi-grid .kpi-val,
html[data-ci-theme="light"] .vd-ap-bar,
html.light .vd-ap-bar { color: #0f172a; }
html[data-ci-theme="light"] .vd-tool-btn,
html.light .vd-tool-btn,
html[data-ci-theme="light"] .vd-log-item,
html.light .vd-log-item {
  background: rgba(255, 255, 255, 0.94);
  color: #0f172a;
  border-color: rgba(71, 85, 105, 0.34);
}
html[data-ci-theme="light"] .vd-lane-lbl,
html.light .vd-lane-lbl {
  background: linear-gradient(180deg, rgba(220, 38, 38, 0.22) 0%, rgba(248, 250, 252, 0.92) 100%);
  color: #0f172a;
  border-color: rgba(185, 28, 28, 0.44);
}
html[data-ci-theme="light"] .vd-vault-wall,
html.light .vd-vault-wall {
  background:
    repeating-linear-gradient(90deg, rgba(154, 114, 40, 0.06) 0 12px, transparent 12px 24px),
    var(--vd-vault-surface),
    rgba(248, 250, 252, 0.94);
  border-color: rgba(154, 114, 40, 0.54);
}
html[data-ci-theme="light"] .vd-vault-title,
html.light .vd-vault-title { color: #7c5818; }
html[data-ci-theme="light"] .vd-vault-hp-val,
html.light .vd-vault-hp-val { color: #0f172a; }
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
  let vdShakeTimerId = null;
  let vdLastHudSnap = null;
  let vdSeenCinemaKeys = new Set();
  let vdPlaybackActive = false;
  let vdPlaybackTimers = [];
  let vdCanvasCtrl = null;
  let vd3dCtrl = null;
  let vd3dCanvas = null;
  let vd3dArena = null;
  let vd3dScript = null;
  let vd3dRequested = false;
  let vd3dMap = "vault";
  const vdNormalize3dMap = (id) => (id === "lava" || id === "ocean" ? id : "vault");
  let vdPendingCanvasEvents = null;
  let vdMetalTileCache = { sig: "", canvas: null };
  let vdSeenJugExamId = "";
  let vdSeenJugIds = new Set();
  let vdAudioCtx = null;
  let vdSoundEnabled = false;
  try {
    vdSoundEnabled = localStorage.getItem("celeste_office_vd_sfx") === "1";
    vd3dRequested = localStorage.getItem("celeste_office_vd_view") === "3d";
    vd3dMap = vdNormalize3dMap(localStorage.getItem("celeste_office_vd_map"));
  } catch (_) {}
  let rapidInFlight = false;
  let rapidFeedbackTimer;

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
      } else if (kind === "aegis") {
        vdTone(ctx, { type: "triangle", freq: 720, endFreq: 420, dur: 0.09, vol: 0.042 });
        vdTone(ctx, { type: "sine", freq: 980, endFreq: 660, dur: 0.06, vol: 0.03, delay: 0.03 });
      } else if (kind === "railgun") {
        vdTone(ctx, { type: "sawtooth", freq: 320, endFreq: 1640, dur: 0.09, vol: 0.04 });
        vdTone(ctx, { type: "sawtooth", freq: 1520, endFreq: 140, dur: 0.22, vol: 0.065, delay: 0.075 });
        vdNoiseHit(ctx, 0.08, 0.11, 0.07);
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
    if (vdCanvasCtrl && typeof vdCanvasCtrl.setHoverTarget === "function") {
      try { vdCanvasCtrl.setHoverTarget(null); } catch (_) {}
    }
    vdPlaybackTimers.forEach((id) => clearTimeout(id));
    vdPlaybackTimers = [];
    vdPlaybackActive = false;
    vd3dCtrl?.clearFx?.();
  };

  const vdClearBoardShake = () => {
    if (vdShakeTimerId !== null) {
      clearTimeout(vdShakeTimerId);
      vdShakeTimerId = null;
    }
    try {
      const b = document.getElementById("vd-board-wrap");
      if (b && b.classList) b.classList.remove("vd-shake-sm", "vd-shake-md");
    } catch (_) {}
  };

  const vdUnmountCanvasLayer = () => {
    vdClearBoardShake();
    if (vdCanvasCtrl && typeof vdCanvasCtrl.destroy === "function") {
      try { vdCanvasCtrl.destroy(); } catch (_) {}
    }
    vdCanvasCtrl = null;
  };

  const vdSaveView = (use3d) => {
    vd3dRequested = use3d;
    try { localStorage.setItem("celeste_office_vd_view", use3d ? "3d" : "2d"); } catch (_) {}
  };

  const vdSave3dMap = (mapId) => {
    vd3dMap = vdNormalize3dMap(mapId);
    try { localStorage.setItem("celeste_office_vd_map", vd3dMap); } catch (_) {}
    return vd3dMap;
  };

  const vdSyncMapControls = (arena, mapId = null) => {
    const board = arena?.board;
    if (!board) return;
    const active = vdNormalize3dMap(mapId ?? (vd3dCtrl?.getMap ? vd3dCtrl.getMap() : vd3dMap));
    board.querySelectorAll("[data-vd-map]").forEach((btn) => {
      const isActive = btn.dataset.vdMap === active;
      btn.setAttribute("aria-pressed", String(isActive));
      btn.classList.toggle("is-active", isActive);
    });
  };

  const vdUnmount3d = () => {
    if (vd3dCtrl) vd3dCtrl.destroy();
    vd3dCtrl = null;
    vd3dCanvas = null;
  };

  const vdSyncCamControls = (arena, camState = null) => {
    const board = arena?.board;
    if (!board) return;
    let preset = "iso";
    let zoom = 1;
    let minZoom = 0.78;
    let maxZoom = 1.65;
    let defaultZoom = 1;
    if (camState) {
      preset = camState.preset || preset;
      zoom = Number(camState.zoom ?? zoom);
      minZoom = Number(camState.minZoom ?? minZoom);
      maxZoom = Number(camState.maxZoom ?? maxZoom);
      defaultZoom = Number(camState.defaultZoom ?? defaultZoom);
    } else if (vd3dCtrl?.getCameraState) {
      const st = vd3dCtrl.getCameraState();
      if (st) {
        preset = st.preset || preset;
        zoom = Number(st.zoom ?? zoom);
        minZoom = Number(st.minZoom ?? minZoom);
        maxZoom = Number(st.maxZoom ?? maxZoom);
        defaultZoom = Number(st.defaultZoom ?? defaultZoom);
      }
    } else {
      try {
        const saved = localStorage.getItem("celeste_office_vd_cam");
        if (saved === "top" || saved === "iso" || saved === "pov") preset = saved;
      } catch (_) {}
    }
    board.querySelectorAll("[data-vd-cam]").forEach((btn) => {
      const active = btn.dataset.vdCam === preset;
      btn.setAttribute("aria-pressed", String(active));
      btn.classList.toggle("is-active", active);
    });
    const outBtn = board.querySelector('[data-vd-zoom="out"]');
    const inBtn = board.querySelector('[data-vd-zoom="in"]');
    const rstBtn = board.querySelector('[data-vd-zoom="reset"]');
    if (outBtn) outBtn.disabled = zoom <= minZoom + 1e-3;
    if (inBtn) inBtn.disabled = zoom >= maxZoom - 1e-3;
    if (rstBtn) rstBtn.disabled = Math.abs(zoom - defaultZoom) <= 1e-3;
  };

  const vdShowView = (arena, use3d) => {
    arena.board.classList.toggle("is-3d", use3d);
    arena.canvas.parentElement.hidden = !use3d;
    arena.canvas.hidden = !use3d;
    const camBar = arena.board.querySelector("#vd-cam-bar");
    if (camBar) camBar.hidden = !use3d;
    arena.board.querySelectorAll("[data-vd-view]").forEach((button) => {
      button.setAttribute("aria-pressed", String((button.dataset.vdView === "3d") === use3d));
    });
    vdSyncCamControls(arena);
    vdSyncMapControls(arena);
    if (use3d) vdUnmountCanvasLayer();
    else if (!vdCanvasCtrl) vdCanvasCtrl = vdMountCanvasLayer(arena.board);
  };

  const vdFallbackTo2d = () => {
    vdUnmount3d();
    vdSaveView(false);
    if (!vd3dArena) return;
    // A fresh canvas lets the user retry after the browser has lost the old context.
    const replacement = vd3dArena.canvas.cloneNode(false);
    replacement.style.cursor = "";
    vd3dArena.canvas.replaceWith(replacement);
    vd3dArena.canvas = replacement;
    vdShowView(vd3dArena, false);
    showToast("Tampilan 3D tidak tersedia. Arena kembali ke 2D.", "warn");
  };

  const vdSyncView = () => {
    const arena = vd3dArena;
    if (!arena) return;
    if (!vd3dRequested) {
      vdUnmount3d();
      vdShowView(arena, false);
      return;
    }
    if (!window.VaultDefense3D) {
      vdShowView(arena, false);
      if (vd3dScript) return;
      vd3dScript = document.createElement("script");
      vd3dScript.async = true;
      vd3dScript.src = "/work/office/assets/work_office_vd3d.js";
      const script = vd3dScript;
      const finish = () => {
        script.remove();
        vd3dScript = null;
        if (!vd3dRequested || !vd3dArena) return;
        if (window.VaultDefense3D) vdSyncView();
        else vdFallbackTo2d();
      };
      script.onload = finish;
      script.onerror = finish;
      document.head.appendChild(script);
      return;
    }
    if (!vd3dCtrl) {
      const findCell = (lane, row) => vd3dArena?.board.querySelector(
        `.vd-cell[data-vd-cell-lane="${lane}"][data-vd-cell-row="${row}"]`
      );
      vd3dCtrl = window.VaultDefense3D.mount(arena.canvas, {
        map: vd3dMap,
        getThemeTokens: () => vdReadThemePalette(vd3dArena.board),
        onCellClick: (lane, row) => {
          const cell = findCell(lane, row);
          if (cell) vd3dArena.activateCell(cell);
        },
        onCellHover: (lane, row) => {
          const cell = findCell(lane, row);
          vd3dArena.canvas.style.cursor = cell?.dataset.vdCellAct ? "pointer" : "";
          vd3dArena.onHoverAction?.(vdHoverActionFromCell(cell, lane, row));
        },
        onCameraChange: (st) => vdSyncCamControls(vd3dArena, st),
        onMapChange: (m) => {
          vd3dMap = vdNormalize3dMap(m);
          vdSyncMapControls(vd3dArena, vd3dMap);
        },
        onContextLost: vdFallbackTo2d,
      });
      if (!vd3dCtrl) return;
      vd3dCanvas = arena.canvas;
    }
    vdShowView(arena, true);
    vd3dCtrl.updateState(arena.exam, arena.meta);
    vd3dCtrl.resize();
    vdSyncCamControls(arena);
    vdSyncMapControls(arena);
  };

  const vdCreateSeededRng = (seed) => {
    let a = (seed >>> 0) || 0x534f5637;
    return () => {
      a = (a + 0x6d2b79f5) >>> 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  };

  const vdParseCssColor = (raw, fallback) => {
    const s = String(raw || "").trim();
    if (!s) return { ...fallback };
    if (s[0] === "#") {
      const hex = s.slice(1);
      if (hex.length === 3 || hex.length === 4) {
        const r = parseInt(hex[0] + hex[0], 16);
        const g = parseInt(hex[1] + hex[1], 16);
        const b = parseInt(hex[2] + hex[2], 16);
        const a = hex.length === 4 ? parseInt(hex[3] + hex[3], 16) / 255 : 1;
        if ([r, g, b].every((n) => !Number.isNaN(n))) return { r, g, b, a };
      } else if (hex.length === 6 || hex.length === 8) {
        const r = parseInt(hex.slice(0, 2), 16);
        const g = parseInt(hex.slice(2, 4), 16);
        const b = parseInt(hex.slice(4, 6), 16);
        const a = hex.length === 8 ? parseInt(hex.slice(6, 8), 16) / 255 : 1;
        if ([r, g, b].every((n) => !Number.isNaN(n))) return { r, g, b, a };
      }
    }
    const m = s.match(/^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)$/i);
    if (m) {
      return {
        r: Math.max(0, Math.min(255, Math.round(Number(m[1])))),
        g: Math.max(0, Math.min(255, Math.round(Number(m[2])))),
        b: Math.max(0, Math.min(255, Math.round(Number(m[3])))),
        a: m[4] === undefined ? 1 : Math.max(0, Math.min(1, Number(m[4]))),
      };
    }
    return { ...fallback };
  };

  const vdRgba = (c, alpha = 1) => {
    const a = Math.max(0, Math.min(1, Number(alpha)));
    return `rgba(${c.r},${c.g},${c.b},${a.toFixed(3)})`;
  };

  const vdMixRgb = (a, b, t) => {
    const k = Math.max(0, Math.min(1, Number(t)));
    return {
      r: Math.round(a.r + (b.r - a.r) * k),
      g: Math.round(a.g + (b.g - a.g) * k),
      b: Math.round(a.b + (b.b - a.b) * k),
      a: 1,
    };
  };

  const vdLuminance = (c) => (0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b) / 255;

  const vdReadThemePalette = (boardEl) => {
    let cs = null;
    let rootCs = null;
    try {
      if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
        cs = boardEl ? window.getComputedStyle(boardEl) : null;
        rootCs = document.documentElement ? window.getComputedStyle(document.documentElement) : null;
      }
    } catch (_) {}
    const readVar = (name, fb) => {
      try {
        const v1 = cs && typeof cs.getPropertyValue === "function" ? cs.getPropertyValue(name).trim() : "";
        if (v1) return v1;
        const v2 = rootCs && typeof rootCs.getPropertyValue === "function" ? rootCs.getPropertyValue(name).trim() : "";
        return v2 || fb;
      } catch (_) {
        return fb;
      }
    };
    const rawGold = readVar("--vd-gold", "#e7c97a");
    const rawGoldDim = readVar("--vd-gold-dim", "rgba(231,201,122,0.36)");
    const rawPanel = readVar("--panel", "#111a2e");
    const rawPanelSoft = readVar("--panel-soft", "#17223a");
    const rawBorder = readVar("--border", "rgba(148,163,184,0.22)");
    const rawAccent = readVar("--accent", "#38bdf8");
    const rawOk = readVar("--ok", "#34d399");
    const rawBad = readVar("--bad", "#f87171");
    const rawWarn = readVar("--warn", "#fbbf24");

    const gold = vdParseCssColor(rawGold, { r: 231, g: 201, b: 122, a: 1 });
    const goldDim = vdParseCssColor(rawGoldDim, { r: 231, g: 201, b: 122, a: 0.36 });
    const panel = vdParseCssColor(rawPanel, { r: 17, g: 26, b: 46, a: 1 });
    const panelSoft = vdParseCssColor(rawPanelSoft, { r: 23, g: 34, b: 58, a: 1 });
    const border = vdParseCssColor(rawBorder, { r: 148, g: 163, b: 184, a: 0.22 });
    const accent = vdParseCssColor(rawAccent, { r: 56, g: 189, b: 248, a: 1 });
    const ok = vdParseCssColor(rawOk, { r: 52, g: 211, b: 153, a: 1 });
    const bad = vdParseCssColor(rawBad, { r: 248, g: 113, b: 113, a: 1 });
    const warn = vdParseCssColor(rawWarn, { r: 251, g: 191, b: 36, a: 1 });

    let mediaLight = false;
    try {
      mediaLight = Boolean(window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches);
    } catch (_) {}
    const docEl = document.documentElement;
    const bodyEl = document.body;
    const attrLight = (el) => {
      if (!el) return false;
      try {
        const dt = el.getAttribute && (el.getAttribute("data-ci-theme") || el.getAttribute("data-theme"));
        if (String(dt || "").toLowerCase() === "light") return true;
        if (el.classList && el.classList.contains && el.classList.contains("light")) return true;
      } catch (_) {}
      return false;
    };
    const isLight = mediaLight || attrLight(docEl) || attrLight(bodyEl) || vdLuminance(panel) > 0.55;
    const sig = `${isLight ? "L" : "D"}|${rawGold}|${rawGoldDim}|${rawPanel}|${rawPanelSoft}|${rawBorder}|${rawAccent}|${rawOk}|${rawBad}`;
    return { gold, goldDim, panel, panelSoft, border, accent, ok, bad, warn, isLight, signature: sig };
  };

  const vdGetBrushedMetalTile = (palette) => {
    if (vdMetalTileCache.sig === palette.signature && vdMetalTileCache.canvas) {
      return vdMetalTileCache.canvas;
    }
    const size = 160;
    let tile = null;
    try {
      tile = document.createElement("canvas");
      tile.width = size;
      tile.height = size;
      const ctx = tile.getContext && tile.getContext("2d");
      if (!ctx) return null;
      const rng = vdCreateSeededRng(0x534f5637);
      const baseA = palette.isLight
        ? vdMixRgb(palette.panel, { r: 30, g: 41, b: 59, a: 1 }, 0.35)
        : vdMixRgb(palette.panel, { r: 8, g: 12, b: 24, a: 1 }, 0.45);
      const baseB = palette.isLight
        ? vdMixRgb(palette.panelSoft, { r: 245, g: 240, b: 228, a: 1 }, 0.25)
        : vdMixRgb(palette.panelSoft, palette.gold, 0.06);

      ctx.fillStyle = vdRgba(baseA, 1);
      ctx.fillRect(0, 0, size, size);

      // Subtle vertical brushed-metal streaks aligned to the corridor axis
      for (let x = 0; x < size; x += 1) {
        const w = 1 + Math.floor(rng() * 2);
        const isHighlight = rng() > 0.48;
        const alpha = (isHighlight ? 0.025 : 0.035) + rng() * 0.04;
        const tint = isHighlight
          ? vdMixRgb(baseB, palette.gold, palette.isLight ? 0.14 : 0.22)
          : { r: 2, g: 6, b: 18, a: 1 };
        ctx.fillStyle = vdRgba(tint, alpha);
        ctx.fillRect(x, 0, w, size);
      }

      // Faint broken machining streaks
      for (let i = 0; i < 110; i += 1) {
        const sx = rng() * size;
        const sy = rng() * size;
        const len = 18 + rng() * 68;
        const bright = rng() > 0.45;
        ctx.fillStyle = bright
          ? vdRgba(vdMixRgb(baseB, { r: 255, g: 250, b: 235, a: 1 }, 0.4), 0.04 + rng() * 0.045)
          : vdRgba({ r: 0, g: 4, b: 12, a: 1 }, 0.06 + rng() * 0.05);
        ctx.fillRect(sx, sy, 1, len);
      }

      // Very subtle cross-machining sheen band
      for (let y = 0; y < size; y += 8) {
        const alpha = 0.015 + rng() * 0.02;
        ctx.fillStyle = vdRgba(baseB, alpha);
        ctx.fillRect(0, y, size, 1);
      }

      // Micro-grain (ImageData with rect fallback)
      if (typeof ctx.createImageData === "function" && typeof ctx.putImageData === "function" && typeof ctx.getImageData === "function") {
        try {
          const img = ctx.getImageData(0, 0, size, size);
          const d = img.data;
          for (let i = 0; i < d.length; i += 4) {
            const n = Math.round((rng() - 0.5) * 14);
            d[i] = Math.max(0, Math.min(255, d[i] + n));
            d[i + 1] = Math.max(0, Math.min(255, d[i + 1] + n));
            d[i + 2] = Math.max(0, Math.min(255, d[i + 2] + n));
          }
          ctx.putImageData(img, 0, 0);
        } catch (_) {}
      } else {
        for (let i = 0; i < 180; i += 1) {
          const gx = Math.floor(rng() * size);
          const gy = Math.floor(rng() * size);
          ctx.fillStyle = rng() > 0.5 ? "rgba(255,255,255,0.035)" : "rgba(0,0,0,0.045)";
          ctx.fillRect(gx, gy, 1, 1);
        }
      }

      vdMetalTileCache = { sig: palette.signature, canvas: tile };
      return tile;
    } catch (_) {
      return null;
    }
  };

  const vdDrawChamferRect = (ctx, x, y, w, h, cut) => {
    const c = Math.max(0, Math.min(cut, w * 0.25, h * 0.25));
    ctx.beginPath();
    ctx.moveTo(x + c, y);
    ctx.lineTo(x + w - c, y);
    ctx.lineTo(x + w, y + c);
    ctx.lineTo(x + w, y + h - c);
    ctx.lineTo(x + w - c, y + h);
    ctx.lineTo(x + c, y + h);
    ctx.lineTo(x, y + h - c);
    ctx.lineTo(x, y + c);
    ctx.closePath();
  };

  const vdMeasureBoardLayout = (boardEl) => {
    const wrapRect = (boardEl && boardEl.getBoundingClientRect)
      ? boardEl.getBoundingClientRect()
      : { left: 0, top: 0, width: 0, height: 0 };
    const w = Math.max(0, Math.round((boardEl && boardEl.clientWidth) || wrapRect.width || 0));
    const h = Math.max(0, Math.round((boardEl && boardEl.clientHeight) || wrapRect.height || 0));
    const rel = (r) => ({
      x: r.left - wrapRect.left,
      y: r.top - wrapRect.top,
      w: r.width,
      h: r.height,
      cx: (r.left - wrapRect.left) + r.width / 2,
      cy: (r.top - wrapRect.top) + r.height / 2,
    });
    const cells = {};
    const lanes = {};
    let maxRow = 3;
    const cellNodes = (boardEl && boardEl.querySelectorAll)
      ? boardEl.querySelectorAll(".vd-cell[data-vd-cell-lane][data-vd-cell-row]")
      : [];
    cellNodes.forEach((node) => {
      if (!node || !node.getBoundingClientRect) return;
      const lane = parseInt(node.getAttribute("data-vd-cell-lane") || (node.dataset && node.dataset.vdCellLane), 10);
      const row = parseInt(node.getAttribute("data-vd-cell-row") || (node.dataset && node.dataset.vdCellRow), 10);
      if (Number.isNaN(lane) || Number.isNaN(row)) return;
      const box = rel(node.getBoundingClientRect());
      if (box.w <= 0 || box.h <= 0) return;
      cells[`${lane}:${row}`] = { ...box, lane, row };
      if (row > maxRow) maxRow = row;
      if (!lanes[lane]) {
        lanes[lane] = { x: box.x, w: box.w, cx: box.cx, topY: box.y, bottomY: box.y + box.h };
      } else {
        lanes[lane].topY = Math.min(lanes[lane].topY, box.y);
        lanes[lane].bottomY = Math.max(lanes[lane].bottomY, box.y + box.h);
      }
    });
    const headNodes = (boardEl && boardEl.querySelectorAll)
      ? boardEl.querySelectorAll(".vd-lane-lbl[data-vd-lane-strike]")
      : [];
    const laneHeads = {};
    headNodes.forEach((node) => {
      if (!node || !node.getBoundingClientRect) return;
      const lane = parseInt(node.getAttribute("data-vd-lane-strike") || (node.dataset && node.dataset.vdLaneStrike), 10);
      if (Number.isNaN(lane)) return;
      const box = rel(node.getBoundingClientRect());
      if (box.w > 0 && box.h > 0) laneHeads[lane] = box;
    });
    const vaultEl = boardEl && boardEl.querySelector ? boardEl.querySelector(".vd-vault-wall") : null;
    const vaultBox = vaultEl && vaultEl.getBoundingClientRect ? rel(vaultEl.getBoundingClientRect()) : null;
    const bridgeEl = boardEl && boardEl.querySelector ? boardEl.querySelector(".vd-conduit-bridge") : null;
    const bridgeBox = bridgeEl && bridgeEl.getBoundingClientRect ? rel(bridgeEl.getBoundingClientRect()) : null;

    return {
      w,
      h,
      maxRow,
      cells,
      lanes,
      laneHeads,
      vaultBox: vaultBox && vaultBox.w > 0 ? vaultBox : null,
      bridgeBox: bridgeBox && bridgeBox.w > 0 ? bridgeBox : null,
      cell(lane, row) {
        return cells[`${lane}:${row}`] || null;
      },
      laneSpan(lane) {
        return lanes[lane] || null;
      },
      vaultRect() {
        return this.vaultBox;
      },
    };
  };

  const vdGetCanvasDpr = (viewportWidth, rawDpr) => {
    const vw = Number(viewportWidth ?? ((typeof window !== "undefined" && window.innerWidth) || 1024));
    const dpr = Math.max(1, Number(rawDpr ?? ((typeof window !== "undefined" && window.devicePixelRatio) || 1)));
    const cap = vw <= 640 ? 1.5 : 2;
    return Math.min(cap, dpr);
  };

  const vdGetParticleBudgets = (viewportWidth) => {
    const vw = Number(viewportWidth ?? ((typeof window !== "undefined" && window.innerWidth) || 1024));
    if (vw <= 640) {
      return { maxBurst: 42, maxDust: 10, maxRings: 20, maxBeams: 12, maxFlashes: 16, maxFloats: 16, scale: 0.55 };
    }
    if (vw <= 900) {
      return { maxBurst: 84, maxDust: 16, maxRings: 26, maxBeams: 14, maxFlashes: 20, maxFloats: 20, scale: 0.8 };
    }
    return { maxBurst: 140, maxDust: 22, maxRings: 32, maxBeams: 16, maxFlashes: 24, maxFloats: 24, scale: 1.0 };
  };

  const vdEaseOutCubic = (t) => {
    const k = Math.max(0, Math.min(1, Number(t) || 0));
    return 1 - Math.pow(1 - k, 3);
  };

  const vdComputeEnemyMoveOffset = (fromRow, toRow, cellPitch, progress) => {
    const delta = (Number(fromRow) - Number(toRow)) * Number(cellPitch || 78);
    const val = -delta * (1 - vdEaseOutCubic(progress));
    return val === 0 ? 0 : val;
  };

  const vdStepFloatingTexts = (floats, dt) => {
    if (!Array.isArray(floats)) return [];
    const step = Math.max(0, Number(dt) || 0);
    const out = [];
    for (let i = 0; i < floats.length; i += 1) {
      const f = floats[i];
      if (!f) continue;
      f.age = (Number(f.age) || 0) + step;
      const life = Math.max(0.05, Number(f.life) || 0.72);
      if (f.age >= life) continue;
      const p = f.age / life;
      f.y = Number(f.y0 ?? f.y ?? 0) - Number(f.rise ?? 32) * vdEaseOutCubic(p);
      if (p < 0.16) f.alpha = p / 0.16;
      else if (p > 0.65) f.alpha = Math.max(0, (1 - p) / 0.35);
      else f.alpha = 1;
      out.push(f);
    }
    return out;
  };

  const vdShouldRun2dLoop = (state) => {
    return Boolean(state && !state.destroyed && !state.is3d && !state.hidden && !state.reducedMotion);
  };

  const vdTriggerBoardShake = (boardEl, level = "sm") => {
    if (!boardEl || vdPrefersReducedMotion()) return;
    if (boardEl.classList && boardEl.classList.contains("is-3d")) return;
    const cls = level === "md" ? "vd-shake-md" : "vd-shake-sm";
    if (vdShakeTimerId !== null) {
      clearTimeout(vdShakeTimerId);
      vdShakeTimerId = null;
    }
    try {
      boardEl.classList.remove("vd-shake-sm", "vd-shake-md");
      // Force reflow so rapid consecutive hits restart shake cleanly
      void boardEl.offsetWidth;
      boardEl.classList.add(cls);
      vdShakeTimerId = setTimeout(() => {
        vdShakeTimerId = null;
        try { boardEl.classList.remove("vd-shake-sm", "vd-shake-md"); } catch (_) {}
      }, level === "md" ? 300 : 240);
    } catch (_) {}
  };

  const vdRenderProceduralBg = (bgCanvas, bgCtx, boardEl, palette) => {
    const layout = vdMeasureBoardLayout(boardEl);
    const w = layout.w;
    const h = layout.h;
    if (w < 4 || h < 4) return null;
    const vw = (typeof window !== "undefined" && window.innerWidth) || w;
    const dpr = vdGetCanvasDpr(vw);
    const bw = Math.round(w * dpr);
    const bh = Math.round(h * dpr);
    if (bgCanvas.width !== bw) bgCanvas.width = bw;
    if (bgCanvas.height !== bh) bgCanvas.height = bh;
    if (typeof bgCtx.setTransform === "function") bgCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    bgCtx.clearRect(0, 0, w, h);

    // 1. Base anodized metallic plate gradient (light from top-left)
    const deepDark = palette.isLight
      ? vdMixRgb(palette.panel, { r: 22, g: 31, b: 48, a: 1 }, 0.30)
      : vdMixRgb(palette.panel, { r: 6, g: 10, b: 22, a: 1 }, 0.56);
    const midMetal = palette.isLight
      ? vdMixRgb(palette.panelSoft, { r: 203, g: 213, b: 225, a: 1 }, 0.55)
      : vdMixRgb(palette.panelSoft, palette.gold, 0.05);
    const baseGrad = bgCtx.createLinearGradient(0, 0, w, h);
    baseGrad.addColorStop(0, vdRgba(midMetal, 0.98));
    baseGrad.addColorStop(0.45, vdRgba(deepDark, palette.isLight ? 0.88 : 0.99));
    baseGrad.addColorStop(1, vdRgba(vdMixRgb(deepDark, { r: 2, g: 6, b: 16, a: 1 }, palette.isLight ? 0.08 : 0.35), 1));
    bgCtx.fillStyle = baseGrad;
    bgCtx.fillRect(0, 0, w, h);

    // 2. Repeated offscreen brushed-metal texture
    const tile = vdGetBrushedMetalTile(palette);
    if (tile && typeof bgCtx.createPattern === "function") {
      try {
        const pat = bgCtx.createPattern(tile, "repeat");
        if (pat) {
          bgCtx.save();
          bgCtx.globalAlpha = palette.isLight ? 0.22 : 0.72;
          bgCtx.fillStyle = pat;
          bgCtx.fillRect(0, 0, w, h);
          bgCtx.restore();
        }
      } catch (_) {}
    }

    // 2b. Subtle tactical blueprint micro-grid across arena
    const gridStep = w <= 420 ? 22 : 28;
    bgCtx.save();
    bgCtx.strokeStyle = vdRgba(palette.accent, palette.isLight ? 0.09 : 0.055);
    bgCtx.lineWidth = 0.7;
    bgCtx.beginPath();
    for (let gx = gridStep; gx < w; gx += gridStep) {
      bgCtx.moveTo(gx, 0);
      bgCtx.lineTo(gx, h);
    }
    for (let gy = gridStep; gy < h; gy += gridStep) {
      bgCtx.moveTo(0, gy);
      bgCtx.lineTo(w, gy);
    }
    bgCtx.stroke();
    bgCtx.restore();

    // 3. Soft directional ambient lighting (spawn crimson top, sovereign gold mid, vault emerald/cyan bottom)
    const addSpot = (cx, cy, rx, color, alpha) => {
      const g = bgCtx.createRadialGradient(cx, cy, 4, cx, cy, Math.max(24, rx));
      g.addColorStop(0, vdRgba(color, alpha));
      g.addColorStop(1, vdRgba(color, 0));
      bgCtx.fillStyle = g;
      bgCtx.fillRect(0, 0, w, h);
    };
    addSpot(w * 0.5, 0, w * 0.55, palette.bad, palette.isLight ? 0.12 : 0.18);
    addSpot(w * 0.42, h * 0.38, w * 0.48, palette.gold, palette.isLight ? 0.08 : 0.09);
    addSpot(w * 0.5, h, w * 0.58, palette.ok, palette.isLight ? 0.14 : 0.2);

    // 4. Outer chamfered sovereign bezel plate + normal-like bevel edges
    vdDrawChamferRect(bgCtx, 2.5, 2.5, w - 5, h - 5, 13);
    bgCtx.strokeStyle = vdRgba(palette.gold, palette.isLight ? 0.38 : 0.34);
    bgCtx.lineWidth = 1;
    bgCtx.stroke();
    // Top-left specular bezel rim
    bgCtx.beginPath();
    bgCtx.moveTo(3, h - 18);
    bgCtx.lineTo(3, 15.5);
    bgCtx.lineTo(15.5, 3);
    bgCtx.lineTo(w - 18, 3);
    bgCtx.strokeStyle = vdRgba(vdMixRgb(palette.gold, { r: 255, g: 248, b: 224, a: 1 }, 0.55), palette.isLight ? 0.34 : 0.38);
    bgCtx.lineWidth = 1.2;
    bgCtx.stroke();
    // Bottom-right shadow bezel rim
    bgCtx.beginPath();
    bgCtx.moveTo(w - 3, 18);
    bgCtx.lineTo(w - 3, h - 15.5);
    bgCtx.lineTo(w - 15.5, h - 3);
    bgCtx.lineTo(18, h - 3);
    bgCtx.strokeStyle = palette.isLight ? "rgba(15,23,42,0.22)" : "rgba(0,0,0,0.52)";
    bgCtx.lineWidth = 1.4;
    bgCtx.stroke();

    // Precision seam ticks along outer side rails
    bgCtx.strokeStyle = vdRgba(palette.border, palette.isLight ? 0.42 : 0.36);
    bgCtx.lineWidth = 1;
    for (let y = 26; y < h - 22; y += 22) {
      bgCtx.beginPath();
      bgCtx.moveTo(4, y);
      bgCtx.lineTo(8, y);
      bgCtx.moveTo(w - 8, y);
      bgCtx.lineTo(w - 4, y);
      bgCtx.stroke();
    }

    // 5. Recessed vertical energy conduit channels per lane (B3 -> vault) + lane neon dividers
    const vaultBottom = layout.vaultBox ? layout.vaultBox.y + 8 : h - 16;
    const laneKeys = Object.keys(layout.lanes).sort((a, b) => Number(a) - Number(b));
    laneKeys.forEach((laneKey, idx) => {
      const span = layout.lanes[laneKey];
      const railW = Math.min(18, Math.max(10, span.w * 0.1));
      const rx = span.cx - railW / 2;
      const ry = span.topY - 2;
      const rh = Math.max(12, vaultBottom - ry);
      bgCtx.fillStyle = palette.isLight ? "rgba(15, 23, 42, 0.12)" : "rgba(2, 6, 16, 0.38)";
      bgCtx.fillRect(rx, ry, railW, rh);
      bgCtx.strokeStyle = palette.isLight ? "rgba(255, 255, 255, 0.36)" : "rgba(255, 255, 255, 0.08)";
      bgCtx.lineWidth = 0.9;
      bgCtx.beginPath();
      bgCtx.moveTo(rx + railW, ry);
      bgCtx.lineTo(rx + railW, ry + rh);
      bgCtx.stroke();
      bgCtx.strokeStyle = palette.isLight ? "rgba(15, 23, 42, 0.18)" : "rgba(0, 0, 0, 0.44)";
      bgCtx.beginPath();
      bgCtx.moveTo(rx, ry);
      bgCtx.lineTo(rx, ry + rh);
      bgCtx.stroke();
      // Subtle center energy vein
      const veinGrad = bgCtx.createLinearGradient(0, ry, 0, ry + rh);
      veinGrad.addColorStop(0, vdRgba(palette.bad, palette.isLight ? 0.32 : 0.28));
      veinGrad.addColorStop(0.5, vdRgba(palette.accent, palette.isLight ? 0.28 : 0.24));
      veinGrad.addColorStop(1, vdRgba(palette.ok, palette.isLight ? 0.38 : 0.38));
      bgCtx.strokeStyle = veinGrad;
      bgCtx.lineWidth = 1.5;
      bgCtx.beginPath();
      bgCtx.moveTo(span.cx, ry);
      bgCtx.lineTo(span.cx, ry + rh);
      bgCtx.stroke();

      // Subtle glowing divider strip between adjacent lanes J0|J1|J2
      if (idx < laneKeys.length - 1) {
        const nextSpan = layout.lanes[laneKeys[idx + 1]];
        const divX = (span.x + span.w + nextSpan.x) / 2;
        const divGrad = bgCtx.createLinearGradient(0, ry, 0, ry + rh);
        divGrad.addColorStop(0, vdRgba(palette.bad, palette.isLight ? 0.35 : 0.34));
        divGrad.addColorStop(0.5, vdRgba(palette.accent, palette.isLight ? 0.30 : 0.28));
        divGrad.addColorStop(1, vdRgba(palette.ok, palette.isLight ? 0.38 : 0.38));
        bgCtx.strokeStyle = divGrad;
        bgCtx.lineWidth = 1.4;
        bgCtx.beginPath();
        bgCtx.moveTo(divX, ry);
        bgCtx.lineTo(divX, ry + rh);
        bgCtx.stroke();
      }
    });

    // 6. Per-cell chamfered armor plates, tactical circuit traces & normal-like bevel strokes
    const rng = vdCreateSeededRng(0x20261229);
    Object.keys(layout.cells).forEach((key) => {
      const c = layout.cells[key];
      const pad = 2;
      const px = c.x + pad;
      const py = c.y + pad;
      const pw = Math.max(8, c.w - pad * 2);
      const ph = Math.max(8, c.h - pad * 2);
      const cut = c.w < 110 ? 5 : 7;
      const isSpawn = c.row === layout.maxRow;
      const isVault = c.row === 0;
      const hiColor = isSpawn ? palette.bad : (isVault ? palette.ok : vdMixRgb(palette.gold, palette.accent, 0.45));

      vdDrawChamferRect(bgCtx, px, py, pw, ph, cut);
      const pGrad = bgCtx.createLinearGradient(px, py, px + pw, py + ph);
      const toneShift = (rng() - 0.5) * 0.03;
      if (palette.isLight) {
        pGrad.addColorStop(0, vdRgba(vdMixRgb({ r: 248, g: 250, b: 252, a: 1 }, hiColor, isSpawn || isVault ? 0.14 : 0.07), 0.72 + toneShift));
        pGrad.addColorStop(0.55, vdRgba({ r: 226, g: 232, b: 240, a: 1 }, 0.62));
        pGrad.addColorStop(1, vdRgba(vdMixRgb({ r: 203, g: 213, b: 225, a: 1 }, hiColor, 0.08), 0.76));
      } else {
        pGrad.addColorStop(0, vdRgba(vdMixRgb(midMetal, hiColor, isSpawn || isVault ? 0.12 : 0.06), 0.62 + toneShift));
        pGrad.addColorStop(0.52, vdRgba(deepDark, 0.56));
        pGrad.addColorStop(1, vdRgba(vdMixRgb(deepDark, { r: 2, g: 6, b: 16, a: 1 }, 0.3), 0.72));
      }
      bgCtx.fillStyle = pGrad;
      bgCtx.fill();

      // Subtle panel border seam
      bgCtx.strokeStyle = vdRgba(palette.border, palette.isLight ? 0.4 : 0.3);
      bgCtx.lineWidth = 0.85;
      bgCtx.stroke();

      // Tactical PCB circuit traces & node dots inside armor plate
      bgCtx.strokeStyle = vdRgba(hiColor, palette.isLight ? 0.16 : 0.12);
      bgCtx.fillStyle = vdRgba(hiColor, palette.isLight ? 0.24 : 0.22);
      bgCtx.lineWidth = 0.8;
      const tX = Math.round(px + 10);
      const tR = Math.round(px + pw - 10);
      const tY = Math.round(py + ph * 0.28);
      const tB = Math.round(py + ph * 0.72);
      bgCtx.beginPath();
      bgCtx.moveTo(tX, tY);
      bgCtx.lineTo(tX + 10, tY);
      bgCtx.lineTo(tX + 14, tY + 4);
      bgCtx.moveTo(tR, tB);
      bgCtx.lineTo(tR - 10, tB);
      bgCtx.lineTo(tR - 14, tB - 4);
      bgCtx.stroke();
      bgCtx.beginPath();
      bgCtx.arc(tX + 14, tY + 4, 1.25, 0, Math.PI * 2);
      bgCtx.arc(tR - 14, tB - 4, 1.25, 0, Math.PI * 2);
      bgCtx.fill();

      // Normal-like directional bevel: top/left highlight
      bgCtx.beginPath();
      bgCtx.moveTo(px + 1, py + ph - cut);
      bgCtx.lineTo(px + 1, py + cut);
      bgCtx.lineTo(px + cut, py + 1);
      bgCtx.lineTo(px + pw - cut, py + 1);
      bgCtx.strokeStyle = vdRgba(hiColor, isSpawn || isVault ? 0.38 : 0.24);
      bgCtx.lineWidth = 1;
      bgCtx.stroke();

      // Bottom/right recessed shadow bevel
      bgCtx.beginPath();
      bgCtx.moveTo(px + pw - 1, py + cut);
      bgCtx.lineTo(px + pw - 1, py + ph - cut);
      bgCtx.lineTo(px + pw - cut, py + ph - 1);
      bgCtx.lineTo(px + cut, py + ph - 1);
      bgCtx.strokeStyle = palette.isLight ? "rgba(15,23,42,0.18)" : "rgba(0,0,0,0.46)";
      bgCtx.lineWidth = 1;
      bgCtx.stroke();

      // Precision recessed seam notches inside armor plate
      bgCtx.strokeStyle = vdRgba(palette.goldDim, 0.22);
      bgCtx.lineWidth = 0.8;
      bgCtx.beginPath();
      bgCtx.moveTo(px + 8, c.cy);
      bgCtx.lineTo(px + 16, c.cy);
      bgCtx.moveTo(px + pw - 16, c.cy);
      bgCtx.lineTo(px + pw - 8, c.cy);
      bgCtx.stroke();

      // Tiny corner fasteners / rivets
      const rOff = cut + 2;
      const rivets = [
        [px + rOff, py + rOff],
        [px + pw - rOff, py + rOff],
        [px + rOff, py + ph - rOff],
        [px + pw - rOff, py + ph - rOff],
      ];
      rivets.forEach(([rx, ry]) => {
        bgCtx.fillStyle = palette.isLight ? "rgba(15,23,42,0.28)" : "rgba(0,0,0,0.52)";
        bgCtx.beginPath();
        bgCtx.arc(rx + 0.5, ry + 0.5, 1.35, 0, Math.PI * 2);
        bgCtx.fill();
        bgCtx.fillStyle = vdRgba(hiColor, 0.48);
        bgCtx.beginPath();
        bgCtx.arc(rx, ry, 1.1, 0, Math.PI * 2);
        bgCtx.fill();
      });
    });

    // 7. Heavy brushed backing plate behind INTI BRANKAS
    if (layout.vaultBox) {
      const vb = layout.vaultBox;
      vdDrawChamferRect(bgCtx, vb.x, vb.y, vb.w, vb.h, 8);
      const vGrad = bgCtx.createLinearGradient(vb.x, vb.y, vb.x, vb.y + vb.h);
      if (palette.isLight) {
        vGrad.addColorStop(0, vdRgba(vdMixRgb({ r: 248, g: 250, b: 252, a: 1 }, palette.gold, 0.14), 0.88));
        vGrad.addColorStop(1, vdRgba(vdMixRgb({ r: 226, g: 232, b: 240, a: 1 }, palette.ok, 0.18), 0.92));
      } else {
        vGrad.addColorStop(0, vdRgba(vdMixRgb(midMetal, palette.gold, 0.14), 0.72));
        vGrad.addColorStop(0.55, vdRgba(deepDark, 0.78));
        vGrad.addColorStop(1, vdRgba(vdMixRgb(deepDark, palette.ok, 0.14), 0.86));
      }
      bgCtx.fillStyle = vGrad;
      bgCtx.fill();
      bgCtx.strokeStyle = vdRgba(palette.gold, palette.isLight ? 0.48 : 0.36);
      bgCtx.lineWidth = 1;
      bgCtx.stroke();
      // Top specular lip
      bgCtx.beginPath();
      bgCtx.moveTo(vb.x + 8, vb.y + 1);
      bgCtx.lineTo(vb.x + vb.w - 8, vb.y + 1);
      bgCtx.strokeStyle = vdRgba(vdMixRgb(palette.gold, { r: 255, g: 255, b: 255, a: 1 }, 0.45), 0.48);
      bgCtx.lineWidth = 1.1;
      bgCtx.stroke();
    }

    // 8. Soft perimeter arena vignette (deeper in dark mode, gentle in light mode)
    const vigR = Math.max(w, h) * 0.74;
    const vig = bgCtx.createRadialGradient(w * 0.5, h * 0.46, Math.min(w, h) * 0.24, w * 0.5, h * 0.5, vigR);
    vig.addColorStop(0, "rgba(0,0,0,0)");
    vig.addColorStop(1, palette.isLight ? "rgba(15,23,42,0.16)" : "rgba(2,6,23,0.52)");
    bgCtx.fillStyle = vig;
    bgCtx.fillRect(0, 0, w, h);

    if (boardEl.classList && typeof boardEl.classList.add === "function") {
      boardEl.classList.add("has-pbr-bg");
    }
    return layout;
  };

  const vdDrawHex = (ctx, cx, cy, radius, rot = 0) => {
    ctx.beginPath();
    for (let i = 0; i < 6; i += 1) {
      const ang = rot + (Math.PI / 3) * i - Math.PI / 2;
      const vx = cx + Math.cos(ang) * radius;
      const vy = cy + Math.sin(ang) * radius;
      if (i === 0) ctx.moveTo(vx, vy);
      else ctx.lineTo(vx, vy);
    }
    ctx.closePath();
  };

  const vdMountCanvasLayer = (boardEl) => {
    const noop = { emitTurnEvents() {}, setHoverTarget() {}, scheduleBgRedraw() {}, isLoopRunning: () => false, getStats: () => ({ dust: 0, particles: 0, floats: 0 }), destroy() {} };
    if (!boardEl || typeof boardEl.querySelector !== "function") return noop;
    const bgCanvas = boardEl.querySelector(".vd-pbr-bg-canvas");
    const fxCanvas = boardEl.querySelector(".vd-pbr-fx-canvas");
    if (!bgCanvas || !fxCanvas || typeof bgCanvas.getContext !== "function") return noop;

    let bgCtx = null;
    let fxCtx = null;
    try {
      bgCtx = bgCanvas.getContext("2d");
      fxCtx = typeof fxCanvas.getContext === "function" ? fxCanvas.getContext("2d") : null;
    } catch (_) {
      return noop;
    }
    if (!bgCtx) return noop;

    let palette = vdReadThemePalette(boardEl);
    let lastLayout = vdRenderProceduralBg(bgCanvas, bgCtx, boardEl, palette);
    let destroyed = false;
    let bgRedrawPending = false;
    let resizeTimer = null;
    let rafId = null;
    let lastTs = 0;
    let ambientTime = 0;
    let ambientDust = [];
    let particles = [];
    let rings = [];
    let beams = [];
    let flashes = [];
    let floats = [];
    let hoverState = null;
    const sheen = { x: 0, y: 0, tx: 0, ty: 0, alpha: 0, targetAlpha: 0, inside: false };

    const getViewportWidth = () => (typeof window !== "undefined" && window.innerWidth) || (lastLayout && lastLayout.w) || 1024;
    const getDpr = () => vdGetCanvasDpr(getViewportWidth());
    const getBudget = () => vdGetParticleBudgets(getViewportWidth());
    const isHidden = () => {
      try { return Boolean(typeof document !== "undefined" && document.hidden); } catch (_) { return false; }
    };
    const is3dActive = () => {
      try { return Boolean(boardEl.classList && boardEl.classList.contains && boardEl.classList.contains("is-3d")); } catch (_) { return false; }
    };
    const canRunLoop = () => vdShouldRun2dLoop({
      destroyed,
      is3d: is3dActive(),
      hidden: isHidden(),
      reducedMotion: vdPrefersReducedMotion(),
    });
    const isDesktopPointer = () => {
      try {
        return Boolean(typeof window !== "undefined" && window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches);
      } catch (_) {
        return false;
      }
    };
    const syncCanvasFxClass = () => {
      try {
        if (!boardEl.classList) return;
        const active = Boolean(fxCtx && !destroyed && !is3dActive() && !vdPrefersReducedMotion());
        boardEl.classList.toggle("has-canvas-fx", active);
      } catch (_) {}
    };
    const initAmbientDust = () => {
      if (!fxCtx || vdPrefersReducedMotion() || is3dActive()) {
        ambientDust = [];
        return;
      }
      const budget = getBudget();
      const w = (lastLayout && lastLayout.w) || boardEl.clientWidth || 360;
      const h = (lastLayout && lastLayout.h) || boardEl.clientHeight || 360;
      const target = budget.maxDust;
      if (ambientDust.length > target) {
        ambientDust.length = target;
      }
      const kinds = ["accent", "ok", "gold"];
      while (ambientDust.length < target) {
        ambientDust.push({
          x: Math.random() * w,
          y: Math.random() * h,
          vx: (Math.random() - 0.5) * 9,
          vy: -6 - Math.random() * 14,
          r: 0.9 + Math.random() * 1.4,
          phase: Math.random() * Math.PI * 2,
          alpha: 0.16 + Math.random() * 0.24,
          colorKey: kinds[ambientDust.length % kinds.length],
        });
      }
    };
    const syncFxCanvasSize = (w, h) => {
      if (!fxCtx || w < 4 || h < 4) return false;
      const dpr = getDpr();
      const bw = Math.round(w * dpr);
      const bh = Math.round(h * dpr);
      if (fxCanvas.width !== bw) fxCanvas.width = bw;
      if (fxCanvas.height !== bh) fxCanvas.height = bh;
      if (typeof fxCtx.setTransform === "function") fxCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return true;
    };
    const clearFxCanvas = () => {
      if (!fxCtx) return;
      try {
        const w = (lastLayout && lastLayout.w) || fxCanvas.width || 0;
        const h = (lastLayout && lastLayout.h) || fxCanvas.height || 0;
        fxCtx.clearRect(0, 0, w, h);
      } catch (_) {}
    };
    const stopLoop = () => {
      if (rafId !== null && typeof cancelAnimationFrame === "function") {
        try { cancelAnimationFrame(rafId); } catch (_) {}
      }
      rafId = null;
      lastTs = 0;
    };
    const clearFxAll = () => {
      particles = [];
      rings = [];
      beams = [];
      flashes = [];
      floats = [];
      hoverState = null;
      ambientDust = [];
      sheen.alpha = 0;
      sheen.targetAlpha = 0;
      sheen.inside = false;
      stopLoop();
      clearFxCanvas();
    };
    const capPush = (arr, item, maxLen) => {
      if (arr.length >= maxLen) arr.shift();
      arr.push(item);
    };
    const pushParticle = (p) => capPush(particles, p, getBudget().maxBurst);
    const pushRing = (rg) => capPush(rings, rg, getBudget().maxRings);
    const pushBeam = (b) => capPush(beams, b, getBudget().maxBeams);
    const pushFlash = (f) => capPush(flashes, f, getBudget().maxFlashes);
    const pushFloat = (x, y, text, color, bgColor, life = 0.78, rise = 34) => {
      capPush(floats, {
        x, y, y0: y, text: String(text || ""),
        color, bgColor, age: 0, life, rise, alpha: 0,
      }, getBudget().maxFloats);
    };
    const scaledCount = (base) => Math.max(2, Math.round(base * getBudget().scale));
    const glowScale = () => (palette.isLight ? 0.65 : 1.0);
    const fxBlend = () => (palette.isLight ? "source-over" : "lighter");
    const softBlend = () => (palette.isLight ? "source-over" : "screen");
    const toneColor = (darkRgb, lightRgb) => (palette.isLight ? lightRgb : darkRgb);

    const drawBrackets = (ctx, x, y, w, h, len, color, lw = 2) => {
      const l = Math.max(5, Math.min(len, w * 0.28, h * 0.28));
      ctx.strokeStyle = color;
      ctx.lineWidth = lw;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(x, y + l); ctx.lineTo(x, y); ctx.lineTo(x + l, y);
      ctx.moveTo(x + w - l, y); ctx.lineTo(x + w, y); ctx.lineTo(x + w, y + l);
      ctx.moveTo(x, y + h - l); ctx.lineTo(x, y + h); ctx.lineTo(x + l, y + h);
      ctx.moveTo(x + w - l, y + h); ctx.lineTo(x + w, y + h); ctx.lineTo(x + w, y + h - l);
      ctx.stroke();
    };

    const drawHoverReticle = (ctx, layout, gs, pulse) => {
      if (!hoverState || !layout) return;
      const tool = hoverState.tool;
      const cRed = toneColor({ r: 248, g: 113, b: 113, a: 1 }, { r: 220, g: 38, b: 38, a: 1 });
      const cGreen = toneColor({ r: 52, g: 211, b: 153, a: 1 }, { r: 5, g: 150, b: 105, a: 1 });
      const cCyan = toneColor({ r: 56, g: 189, b: 248, a: 1 }, { r: 2, g: 132, b: 199, a: 1 });
      const cTeal = toneColor({ r: 45, g: 212, b: 191, a: 1 }, { r: 13, g: 148, b: 136, a: 1 });
      const cViolet = toneColor({ r: 192, g: 132, b: 252, a: 1 }, { r: 126, g: 34, b: 206, a: 1 });

      ctx.save();
      if (tool === "repair" && layout.vaultBox) {
        const vb = layout.vaultBox;
        ctx.strokeStyle = vdRgba(cGreen, (0.62 + pulse * 0.3) * gs);
        ctx.lineWidth = 2.2;
        vdDrawChamferRect(ctx, vb.x - 1, vb.y - 1, vb.w + 2, vb.h + 2, 9);
        ctx.stroke();
        drawBrackets(ctx, vb.x + 2, vb.y + 2, vb.w - 4, vb.h - 4, 14, vdRgba(cTeal, 0.92 * gs), 2.4);
        ctx.restore();
        return;
      }

      if (tool === "strike") {
        const span = layout.laneSpan(hoverState.lane);
        if (span) {
          const topY = span.topY;
          const colH = Math.max(12, span.bottomY - topY);
          // Subtle aiming rail down the lane
          ctx.setLineDash([6, 5]);
          ctx.strokeStyle = vdRgba(cRed, (0.45 + pulse * 0.25) * gs);
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          ctx.moveTo(span.cx, topY);
          const tc = (hoverState.targetRow !== null && hoverState.targetRow !== undefined)
            ? layout.cell(hoverState.lane, hoverState.targetRow)
            : null;
          ctx.lineTo(span.cx, tc ? tc.cy : span.bottomY);
          ctx.stroke();
          ctx.setLineDash([]);
          if (tc) {
            const pad = 4 - pulse * 1.4;
            drawBrackets(ctx, tc.x + pad, tc.y + pad, tc.w - pad * 2, tc.h - pad * 2, 13, vdRgba(cRed, 0.95), 2.3);
            const rRing = Math.min(tc.w, tc.h) * (0.28 + pulse * 0.04);
            ctx.strokeStyle = vdRgba(cRed, 0.8 * gs);
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.arc(tc.cx, tc.cy, rRing, 0, Math.PI * 2);
            ctx.stroke();
            // Crosshair ticks
            ctx.beginPath();
            ctx.moveTo(tc.cx - rRing - 5, tc.cy); ctx.lineTo(tc.cx - rRing + 4, tc.cy);
            ctx.moveTo(tc.cx + rRing - 4, tc.cy); ctx.lineTo(tc.cx + rRing + 5, tc.cy);
            ctx.moveTo(tc.cx, tc.cy - rRing - 5); ctx.lineTo(tc.cx, tc.cy - rRing + 4);
            ctx.moveTo(tc.cx, tc.cy + rRing - 4); ctx.lineTo(tc.cx, tc.cy + rRing + 5);
            ctx.stroke();
          } else {
            drawBrackets(ctx, span.x + 3, topY + 3, span.w - 6, colH - 6, 12, vdRgba(cRed, 0.45), 1.6);
          }
        }
        ctx.restore();
        return;
      }

      // Deploy blueprint reticle
      const cell = layout.cell(hoverState.lane, hoverState.row);
      const span = layout.laneSpan(hoverState.lane);
      if (cell) {
        const dc = tool === "railgun" ? cViolet : (tool === "aegis" ? cTeal : (tool === "barrier" ? cCyan : cGreen));
        const pad = 4 - pulse * 1.2;
        drawBrackets(ctx, cell.x + pad, cell.y + pad, cell.w - pad * 2, cell.h - pad * 2, 13, vdRgba(dc, 0.96), 2.2);
        if (tool === "barrier" || tool === "aegis") {
          const hr = Math.min(cell.w, cell.h) * (0.31 + pulse * 0.03);
          vdDrawHex(ctx, cell.cx, cell.cy, hr, 0);
          ctx.fillStyle = vdRgba(dc, 0.10 * gs);
          ctx.fill();
          ctx.strokeStyle = vdRgba(dc, 0.72 * gs);
          ctx.lineWidth = 1.6;
          ctx.stroke();
        }
        if ((tool === "railgun" || tool === "sentinel" || tool === "aegis") && span) {
          const endY = tool === "railgun"
            ? span.topY + 2
            : (hoverState.targetRow !== null && hoverState.targetRow !== undefined
              ? (layout.cell(hoverState.lane, hoverState.targetRow)?.cy ?? span.topY + 6)
              : null);
          if (endY !== null) {
            ctx.setLineDash(tool === "railgun" ? [8, 4] : [5, 5]);
            ctx.strokeStyle = vdRgba(dc, 0.85 * gs);
            ctx.lineWidth = tool === "railgun" ? 2.4 : 1.7;
            ctx.beginPath();
            ctx.moveTo(cell.cx, cell.y + 8);
            ctx.lineTo(cell.cx, endY);
            ctx.stroke();
            ctx.setLineDash([]);
          }
          if (tool === "railgun" && Array.isArray(hoverState.targetRows)) {
            hoverState.targetRows.forEach((tr) => {
              const tc = layout.cell(hoverState.lane, tr);
              if (!tc) return;
              ctx.strokeStyle = vdRgba(cViolet, 0.9 * gs);
              ctx.lineWidth = 1.8;
              ctx.beginPath();
              ctx.arc(tc.cx, tc.cy, Math.min(tc.w, tc.h) * 0.24, 0, Math.PI * 2);
              ctx.stroke();
            });
          }
        }
      }
      ctx.restore();
    };

    const drawFrame = (isStatic = false) => {
      if (!fxCtx || destroyed || is3dActive()) return;
      const w = (lastLayout && lastLayout.w) || boardEl.clientWidth || 0;
      const h = (lastLayout && lastLayout.h) || boardEl.clientHeight || 0;
      if (w < 4 || h < 4) return;
      if (!syncFxCanvasSize(w, h)) return;
      fxCtx.clearRect(0, 0, w, h);
      const gs = glowScale();
      const pulse = isStatic ? 0.5 : (0.5 + 0.5 * Math.sin(ambientTime * 1.4));
      const slowPulse = isStatic ? 0.45 : (0.5 + 0.5 * Math.sin(ambientTime * 0.85));

      // 0. Subtle ambient neon zone pulse & floating energy dust (skipped in static reduced-motion frame)
      if (!isStatic && lastLayout) {
        fxCtx.save();
        fxCtx.globalCompositeOperation = softBlend();
        // Spawn gate (top) subtle breathing crimson glow
        const spGrad = fxCtx.createLinearGradient(0, 0, 0, Math.min(54, h * 0.16));
        spGrad.addColorStop(0, vdRgba(palette.bad, (0.04 + slowPulse * 0.05) * gs));
        spGrad.addColorStop(1, vdRgba(palette.bad, 0));
        fxCtx.fillStyle = spGrad;
        fxCtx.fillRect(0, 0, w, Math.min(54, h * 0.16));
        // Vault Core (bottom) subtle breathing emerald-cyan glow
        if (lastLayout.vaultBox) {
          const vb = lastLayout.vaultBox;
          const vGrad = fxCtx.createRadialGradient(vb.cx, vb.cy, 6, vb.cx, vb.cy, Math.max(80, vb.w * 0.55));
          vGrad.addColorStop(0, vdRgba(palette.ok, (0.06 + slowPulse * 0.07) * gs));
          vGrad.addColorStop(1, vdRgba(palette.ok, 0));
          fxCtx.fillStyle = vGrad;
          fxCtx.fillRect(0, Math.max(0, vb.y - 60), w, vb.h + 70);
        }
        // Subtle pulsing lane divider beacons
        const lKeys = Object.keys(lastLayout.lanes).sort((a, b) => Number(a) - Number(b));
        for (let i = 0; i < lKeys.length - 1; i += 1) {
          const a = lastLayout.lanes[lKeys[i]];
          const b = lastLayout.lanes[lKeys[i + 1]];
          const divX = (a.x + a.w + b.x) / 2;
          fxCtx.strokeStyle = vdRgba(palette.accent, (0.08 + slowPulse * 0.12) * gs);
          fxCtx.lineWidth = 1.6;
          fxCtx.beginPath();
          fxCtx.moveTo(divX, a.topY);
          fxCtx.lineTo(divX, a.bottomY);
          fxCtx.stroke();
        }
        fxCtx.restore();

        // Ambient drifting energy dust specks
        if (ambientDust.length) {
          fxCtx.save();
          fxCtx.globalCompositeOperation = palette.isLight ? "source-over" : "lighter";
          for (let i = 0; i < ambientDust.length; i += 1) {
            const d = ambientDust[i];
            const tw = 0.55 + 0.45 * Math.sin(ambientTime * 1.9 + d.phase);
            const c = d.colorKey === "ok" ? palette.ok : (d.colorKey === "gold" ? palette.gold : palette.accent);
            fxCtx.fillStyle = vdRgba(c, d.alpha * tw * (palette.isLight ? 0.55 : 0.9));
            fxCtx.beginPath();
            fxCtx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
            fxCtx.fill();
          }
          fxCtx.restore();
        }
      }

      // 0b. Hover reticle & blueprint preview
      if (hoverState) {
        drawHoverReticle(fxCtx, lastLayout, gs, pulse);
      }

      if (!isStatic) {
        // 1. Desktop cursor specular sheen (soft anisotropic metallic highlight)
        if (sheen.alpha > 0.005) {
          fxCtx.save();
          fxCtx.globalCompositeOperation = softBlend();
          const r = Math.min(220, Math.max(115, w * 0.28));
          const g = fxCtx.createRadialGradient(sheen.x, sheen.y, 4, sheen.x, sheen.y, r);
          const sc = toneColor({ r: 248, g: 234, b: 190, a: 1 }, { r: 255, g: 244, b: 210, a: 1 });
          g.addColorStop(0, vdRgba(sc, 0.14 * sheen.alpha * gs));
          g.addColorStop(0.38, vdRgba(palette.gold, 0.065 * sheen.alpha * gs));
          g.addColorStop(1, vdRgba(palette.gold, 0));
          fxCtx.fillStyle = g;
          fxCtx.fillRect(0, 0, w, h);
          const streak = fxCtx.createLinearGradient(sheen.x - 16, 0, sheen.x + 16, 0);
          streak.addColorStop(0, "rgba(255,255,255,0)");
          streak.addColorStop(0.5, vdRgba(sc, 0.09 * sheen.alpha * gs));
          streak.addColorStop(1, "rgba(255,255,255,0)");
          fxCtx.fillStyle = streak;
          fxCtx.fillRect(sheen.x - 16, Math.max(0, sheen.y - r * 0.65), 32, Math.min(h, r * 1.3));
          fxCtx.restore();
        }

        // 2. Floor bounce light / radial flashes
        flashes.forEach((f) => {
          const p = Math.max(0, Math.min(1, f.age / f.life));
          const ease = 1 - p * p;
          fxCtx.save();
          fxCtx.globalCompositeOperation = softBlend();
          if (f.kind === "rect") {
            const g = fxCtx.createLinearGradient(f.x - f.w / 2, f.y, f.x + f.w / 2, f.y);
            g.addColorStop(0, vdRgba(f.color, 0));
            g.addColorStop(0.5, vdRgba(f.color, f.alpha * ease * gs));
            g.addColorStop(1, vdRgba(f.color, 0));
            fxCtx.fillStyle = g;
            fxCtx.fillRect(f.x - f.w / 2, f.y, f.w, f.h);
          } else {
            const rad = f.r0 + (f.r1 - f.r0) * p;
            const g = fxCtx.createRadialGradient(f.x, f.y, 2, f.x, f.y, Math.max(6, rad));
            g.addColorStop(0, vdRgba(f.color, f.alpha * ease * gs));
            g.addColorStop(1, vdRgba(f.color, 0));
            fxCtx.fillStyle = g;
            fxCtx.beginPath();
            fxCtx.arc(f.x, f.y, Math.max(6, rad), 0, Math.PI * 2);
            fxCtx.fill();
          }
          fxCtx.restore();
        });

        // 3. Beams & fast tracers
        beams.forEach((b) => {
          if (b.age < 0) return;
          const p = Math.max(0, Math.min(1, b.age / b.life));
          const alpha = (1 - p) * (b.coreAlpha || 1) * gs;
          fxCtx.save();
          fxCtx.globalCompositeOperation = fxBlend();
          const curY2 = b.travel ? b.y1 + (b.y2 - b.y1) * Math.min(1, p * 2.1) : b.y2;
          const curY1 = b.travel ? b.y1 + (b.y2 - b.y1) * Math.max(0, p * 1.65 - 0.55) : b.y1;
          fxCtx.strokeStyle = vdRgba(b.glowColor, alpha * 0.62);
          fxCtx.lineWidth = (b.width * 2.8) * (1 - p * 0.35);
          fxCtx.lineCap = "round";
          fxCtx.beginPath();
          fxCtx.moveTo(b.x, curY1);
          fxCtx.lineTo(b.x, curY2);
          fxCtx.stroke();
          fxCtx.strokeStyle = vdRgba(b.midColor || b.glowColor, alpha * 0.88);
          fxCtx.lineWidth = (b.width * 1.35) * (1 - p * 0.25);
          fxCtx.beginPath();
          fxCtx.moveTo(b.x, curY1);
          fxCtx.lineTo(b.x, curY2);
          fxCtx.stroke();
          fxCtx.strokeStyle = vdRgba(b.coreColor || { r: 255, g: 255, b: 255, a: 1 }, alpha);
          fxCtx.lineWidth = Math.max(1.2, b.width * 0.5 * (1 - p * 0.3));
          fxCtx.beginPath();
          fxCtx.moveTo(b.x, curY1);
          fxCtx.lineTo(b.x, curY2);
          fxCtx.stroke();
          fxCtx.restore();
        });

        // 4. Shockwave rings & geometric hex waves
        rings.forEach((rg) => {
          if (rg.age < 0) return;
          const p = Math.max(0, Math.min(1, rg.age / rg.life));
          const easeOut = vdEaseOutCubic(p);
          const rad = rg.r0 + (rg.r1 - rg.r0) * easeOut;
          const alpha = (1 - p) * (rg.alpha || 0.9) * gs;
          fxCtx.save();
          fxCtx.globalCompositeOperation = fxBlend();
          fxCtx.strokeStyle = vdRgba(rg.color, alpha);
          fxCtx.lineWidth = Math.max(1, (rg.lineWidth || 2) * (1 - p * 0.55));
          if (rg.shape === "hex") {
            vdDrawHex(fxCtx, rg.x, rg.y, rad, (rg.rot || 0) + p * (rg.spin || 0));
            if (rg.fillAlpha) {
              fxCtx.fillStyle = vdRgba(rg.color, rg.fillAlpha * (1 - p) * gs);
              fxCtx.fill();
            }
            fxCtx.stroke();
          } else if (rg.shape === "ellipse") {
            fxCtx.beginPath();
            fxCtx.ellipse(rg.x, rg.y, Math.max(2, rad), Math.max(1.5, rad * (rg.ratioY || 0.34)), 0, 0, Math.PI * 2);
            fxCtx.stroke();
          } else {
            fxCtx.beginPath();
            fxCtx.arc(rg.x, rg.y, Math.max(2, rad), 0, Math.PI * 2);
            fxCtx.stroke();
          }
          fxCtx.restore();
        });

        // 5. Particles (sparks, embers, dust, healing wisps)
        particles.forEach((pt) => {
          const p = Math.max(0, Math.min(1, pt.age / pt.life));
          const alpha = (1 - p) * (pt.alpha || 1) * (pt.kind === "ember" ? 0.94 : gs);
          if (alpha <= 0.01) return;
          fxCtx.save();
          fxCtx.globalCompositeOperation = pt.kind === "dust" ? "source-over" : fxBlend();
          if (pt.kind === "spark") {
            const tail = 0.035;
            fxCtx.strokeStyle = vdRgba(pt.color, alpha);
            fxCtx.lineWidth = Math.max(1, pt.size);
            fxCtx.lineCap = "round";
            fxCtx.beginPath();
            fxCtx.moveTo(pt.x, pt.y);
            fxCtx.lineTo(pt.x - pt.vx * tail, pt.y - pt.vy * tail);
            fxCtx.stroke();
            fxCtx.fillStyle = vdRgba({ r: 255, g: 252, b: 240, a: 1 }, alpha * 0.85);
            fxCtx.beginPath();
            fxCtx.arc(pt.x, pt.y, Math.max(0.8, pt.size * 0.5), 0, Math.PI * 2);
            fxCtx.fill();
          } else {
            fxCtx.fillStyle = vdRgba(pt.color, alpha);
            fxCtx.beginPath();
            fxCtx.arc(pt.x, pt.y, Math.max(0.9, pt.size * (pt.kind === "dust" ? 1 + p * 0.8 : 1 - p * 0.35)), 0, Math.PI * 2);
            fxCtx.fill();
          }
          fxCtx.restore();
        });

        // 6. Floating combat/status texts (ease-out rise + fade-out)
        if (floats.length) {
          fxCtx.save();
          fxCtx.font = "800 11.5px system-ui, -apple-system, sans-serif";
          fxCtx.textAlign = "center";
          fxCtx.textBaseline = "middle";
          floats.forEach((ft) => {
            if (ft.alpha <= 0.01) return;
            fxCtx.globalAlpha = ft.alpha;
            const tw = fxCtx.measureText ? fxCtx.measureText(ft.text).width : ft.text.length * 6.8;
            const pw = tw + 12;
            const ph = 18;
            const bx = ft.x - pw / 2;
            const by = ft.y - ph / 2;
            fxCtx.fillStyle = ft.bgColor || "rgba(11, 17, 32, 0.92)";
            if (typeof fxCtx.roundRect === "function") {
              fxCtx.beginPath();
              fxCtx.roundRect(bx, by, pw, ph, 9);
              fxCtx.fill();
            } else {
              fxCtx.fillRect(bx, by, pw, ph);
            }
            fxCtx.strokeStyle = ft.color;
            fxCtx.lineWidth = 1.2;
            if (typeof fxCtx.roundRect === "function") fxCtx.stroke();
            else fxCtx.strokeRect(bx, by, pw, ph);
            fxCtx.fillStyle = ft.color;
            fxCtx.fillText(ft.text, ft.x, ft.y + 0.5);
          });
          fxCtx.restore();
        }
      }
    };

    const tick = (ts) => {
      if (!canRunLoop()) {
        stopLoop();
        if (is3dActive() || isHidden() || vdPrefersReducedMotion()) {
          clearFxCanvas();
        }
        return;
      }
      const dt = lastTs ? Math.min(0.05, Math.max(0.004, (ts - lastTs) / 1000)) : 0.016;
      lastTs = ts;
      ambientTime += dt;

      // Update ambient energy dust
      const w = (lastLayout && lastLayout.w) || boardEl.clientWidth || 360;
      const h = (lastLayout && lastLayout.h) || boardEl.clientHeight || 360;
      for (let i = 0; i < ambientDust.length; i += 1) {
        const d = ambientDust[i];
        d.x += (d.vx + Math.sin(ambientTime * 0.9 + d.phase) * 5) * dt;
        d.y += d.vy * dt;
        if (d.y < -4) { d.y = h + 4; d.x = Math.random() * w; }
        if (d.x < -4) d.x = w + 4;
        if (d.x > w + 4) d.x = -4;
      }

      // Update flashes, beams, rings, particles, floating texts
      flashes = flashes.filter((f) => { f.age += dt; return f.age < f.life; });
      beams = beams.filter((b) => { b.age += dt; return b.age < b.life; });
      rings = rings.filter((rg) => { rg.age += dt; return rg.age < rg.life; });
      particles = particles.filter((pt) => {
        pt.age += dt;
        if (pt.age >= pt.life) return false;
        if (pt.sway) pt.vx += Math.sin(pt.age * pt.swayFreq + pt.phase) * pt.sway * dt;
        pt.vy += (pt.gravity || 0) * dt;
        pt.x += pt.vx * dt;
        pt.y += pt.vy * dt;
        if (pt.bounceY !== undefined && pt.y > pt.bounceY && pt.vy > 0) {
          pt.y = pt.bounceY;
          pt.vy = -pt.vy * (pt.restitution || 0.45);
          pt.vx *= 0.72;
        }
        if (pt.drag) {
          const damp = Math.pow(pt.drag, dt * 60);
          pt.vx *= damp;
          pt.vy *= damp;
        }
        return true;
      });
      floats = vdStepFloatingTexts(floats, dt);

      // Update desktop cursor specular sheen smoothly
      const ease = Math.min(1, dt * 10);
      sheen.x += (sheen.tx - sheen.x) * ease;
      sheen.y += (sheen.ty - sheen.y) * ease;
      sheen.alpha += (sheen.targetAlpha - sheen.alpha) * Math.min(1, dt * (sheen.targetAlpha > sheen.alpha ? 8 : 5));
      if (Math.hypot(sheen.x - sheen.tx, sheen.y - sheen.ty) < 0.35 && Math.abs(sheen.alpha - sheen.targetAlpha) < 0.005) {
        sheen.x = sheen.tx;
        sheen.y = sheen.ty;
        sheen.alpha = sheen.targetAlpha;
      }

      drawFrame(false);
      rafId = requestAnimationFrame(tick);
    };

    const ensureLoop = () => {
      syncCanvasFxClass();
      if (!canRunLoop() || !fxCtx) {
        stopLoop();
        return;
      }
      if (typeof requestAnimationFrame !== "function") return;
      if (!ambientDust.length) initAmbientDust();
      if (rafId === null) {
        lastTs = 0;
        rafId = requestAnimationFrame(tick);
      }
    };

    const setHoverTarget = (info) => {
      if (destroyed || !fxCtx || is3dActive()) return;
      hoverState = info ? { ...info } : null;
      if (vdPrefersReducedMotion()) {
        // 1 crisp static highlight frame, zero continuous rAF loop
        lastLayout = vdMeasureBoardLayout(boardEl);
        if (hoverState) drawFrame(true);
        else clearFxCanvas();
        return;
      }
      ensureLoop();
    };

    const spawnBurst = (cx, cy, count, opts) => {
      const n = scaledCount(count);
      for (let i = 0; i < n; i += 1) {
        const ang = (opts.angleMin ?? 0) + Math.random() * ((opts.angleMax ?? Math.PI * 2) - (opts.angleMin ?? 0));
        const spd = (opts.speedMin ?? 45) + Math.random() * ((opts.speedMax ?? 160) - (opts.speedMin ?? 45));
        pushParticle({
          kind: opts.kind || "spark",
          x: cx + (Math.random() - 0.5) * (opts.jitterX || 8),
          y: cy + (Math.random() - 0.5) * (opts.jitterY || 8),
          vx: Math.cos(ang) * spd,
          vy: Math.sin(ang) * spd,
          size: (opts.sizeMin ?? 1.6) + Math.random() * ((opts.sizeMax ?? 3.0) - (opts.sizeMin ?? 1.6)),
          color: opts.altColor && Math.random() > 0.55 ? opts.altColor : opts.color,
          life: (opts.lifeMin ?? 0.28) + Math.random() * ((opts.lifeMax ?? 0.55) - (opts.lifeMin ?? 0.28)),
          age: 0,
          alpha: opts.alpha ?? 0.95,
          gravity: opts.gravity ?? 0,
          bounceY: opts.bounceY,
          restitution: opts.restitution,
          drag: opts.drag ?? 0.96,
          sway: opts.sway || 0,
          swayFreq: 5 + Math.random() * 5,
          phase: Math.random() * Math.PI * 2,
        });
      }
    };

    const emitTurnEvents = (events) => {
      if (destroyed || !fxCtx || vdPrefersReducedMotion() || isHidden() || is3dActive()) return;
      if (!Array.isArray(events) || !events.length) return;
      const layout = vdMeasureBoardLayout(boardEl);
      lastLayout = layout;
      if (layout.w < 4 || layout.h < 4) return;
      syncFxCanvasSize(layout.w, layout.h);

      const cRed = toneColor({ r: 248, g: 113, b: 113, a: 1 }, { r: 220, g: 38, b: 38, a: 1 });
      const cAmber = toneColor({ r: 251, g: 191, b: 36, a: 1 }, { r: 217, g: 119, b: 6, a: 1 });
      const cTeal = toneColor({ r: 45, g: 212, b: 191, a: 1 }, { r: 13, g: 148, b: 136, a: 1 });
      const cGreen = toneColor({ r: 52, g: 211, b: 153, a: 1 }, { r: 5, g: 150, b: 105, a: 1 });
      const cCyan = toneColor({ r: 56, g: 189, b: 248, a: 1 }, { r: 2, g: 132, b: 199, a: 1 });
      const cViolet = toneColor({ r: 192, g: 132, b: 252, a: 1 }, { r: 126, g: 34, b: 206, a: 1 });
      const cWhiteViolet = toneColor({ r: 245, g: 232, b: 255, a: 1 }, { r: 243, g: 232, b: 255, a: 1 });
      const cGold = palette.gold;
      const floatBg = palette.isLight ? "rgba(255,255,255,0.94)" : "rgba(11,17,32,0.92)";
      let shakeLevel = "";
      const bumpShake = (lvl) => {
        if (lvl === "md" || !shakeLevel) shakeLevel = lvl;
      };

      events.forEach((ev) => {
        if (!ev || !ev.kind) return;
        if (ev.kind === "strike") {
          const span = layout.laneSpan(ev.lane);
          const targetCell = (ev.targetRow !== null && ev.targetRow !== undefined) ? layout.cell(ev.lane, ev.targetRow) : null;
          if (!span) return;
          const endY = targetCell ? targetCell.cy : span.bottomY;
          pushBeam({
            x: span.cx, y1: span.topY - 6, y2: endY, travel: true,
            width: 5.5, life: 0.36, age: 0,
            glowColor: cRed, midColor: cAmber, coreColor: { r: 255, g: 245, b: 235, a: 1 },
          });
          pushFlash({
            kind: "rect", x: span.cx, y: span.topY, w: span.w * 1.15, h: Math.max(24, endY - span.topY + 24),
            color: cRed, alpha: 0.24, life: 0.4, age: 0,
          });
          if (targetCell) {
            pushFlash({ kind: "circle", x: targetCell.cx, y: targetCell.cy, r0: 8, r1: targetCell.w * 0.62, color: cAmber, alpha: 0.48, life: 0.34, age: 0 });
            spawnBurst(targetCell.cx, targetCell.cy, ev.ko ? 22 : 16, {
              kind: "spark", color: cAmber, altColor: cRed,
              speedMin: 65, speedMax: ev.ko ? 245 : 210, gravity: 380,
              bounceY: targetCell.y + targetCell.h - 4, restitution: 0.45,
              lifeMin: 0.34, lifeMax: 0.62, sizeMin: 1.5, sizeMax: 2.9,
            });
            pushFloat(targetCell.cx, targetCell.y + targetCell.h * 0.34, ev.ko ? "KO!" : "-3", ev.ko ? vdRgba(cAmber, 1) : vdRgba(cRed, 1), floatBg, 0.78, ev.ko ? 42 : 30);
            if (ev.ko) {
              pushRing({ shape: "circle", x: targetCell.cx, y: targetCell.cy, r0: 10, r1: Math.min(targetCell.w, targetCell.h) * 0.72, color: cAmber, lineWidth: 2.4, life: 0.42, age: 0 });
              bumpShake("md");
            } else {
              bumpShake("sm");
            }
          }
        } else if (ev.kind === "sentinel") {
          const fromCell = layout.cell(ev.lane, ev.fromRow);
          const targetCell = layout.cell(ev.lane, ev.targetRow);
          if (!fromCell || !targetCell) return;
          pushFlash({ kind: "circle", x: fromCell.cx, y: fromCell.y + 8, r0: 4, r1: 28, color: cGreen, alpha: 0.72, life: 0.2, age: 0 });
          pushBeam({
            x: fromCell.cx, y1: fromCell.y + 6, y2: targetCell.cy,
            width: 3.4, life: 0.26, age: 0, travel: true,
            glowColor: cTeal, midColor: cGreen, coreColor: { r: 236, g: 253, b: 245, a: 1 },
          });
          spawnBurst(targetCell.cx, targetCell.cy, ev.ko ? 16 : 12, {
            kind: "spark", color: cGreen, altColor: cTeal,
            speedMin: 55, speedMax: 165, gravity: 220,
            bounceY: targetCell.y + targetCell.h - 4, restitution: 0.38,
            lifeMin: 0.25, lifeMax: 0.48, sizeMin: 1.4, sizeMax: 2.5,
          });
          pushFloat(targetCell.cx, targetCell.y + targetCell.h * 0.34, ev.ko ? "KO!" : "-2", ev.ko ? vdRgba(cAmber, 1) : vdRgba(cGreen, 1), floatBg, 0.72, 30);
          if (ev.ko) bumpShake("sm");
        } else if (ev.kind === "aegis") {
          const fromCell = layout.cell(ev.lane, ev.fromRow);
          const targetCell = layout.cell(ev.lane, ev.targetRow);
          if (!fromCell || !targetCell) return;
          pushBeam({
            x: fromCell.cx, y1: fromCell.y + 6, y2: targetCell.cy,
            width: 3, life: 0.25, age: 0, travel: true,
            glowColor: cTeal, midColor: cCyan, coreColor: { r: 240, g: 253, b: 250, a: 1 },
          });
          pushRing({
            shape: "hex", x: fromCell.cx, y: fromCell.cy,
            r0: 14, r1: Math.min(fromCell.w, fromCell.h) * 0.56,
            color: cTeal, fillAlpha: 0.18, lineWidth: 2.1, life: 0.4, age: 0, rot: 0, spin: 0.18,
          });
          spawnBurst(targetCell.cx, targetCell.cy, 8, {
            kind: "spark", color: cTeal, altColor: cGreen,
            speedMin: 40, speedMax: 120, lifeMin: 0.22, lifeMax: 0.42,
          });
          pushFloat(targetCell.cx, targetCell.y + targetCell.h * 0.34, ev.ko ? "KO!" : "-1", ev.ko ? vdRgba(cAmber, 1) : vdRgba(cTeal, 1), floatBg, 0.7, 28);
        } else if (ev.kind === "railgun") {
          const fromCell = layout.cell(ev.lane, ev.fromRow);
          const span = layout.laneSpan(ev.lane);
          if (!fromCell || !span) return;
          const topY = span.topY - 8;
          pushBeam({
            x: span.cx, y1: fromCell.y + 4, y2: topY,
            width: 9.5, life: 0.62, age: 0,
            glowColor: cViolet, midColor: cWhiteViolet, coreColor: { r: 255, g: 255, b: 255, a: 1 },
          });
          pushFlash({
            kind: "rect", x: span.cx, y: topY, w: span.w * 1.48, h: Math.max(40, fromCell.y + fromCell.h - topY),
            color: cViolet, alpha: 0.32, life: 0.64, age: 0,
          });
          pushFlash({
            kind: "circle", x: span.cx, y: fromCell.y + 6, r0: 8, r1: 42, color: cWhiteViolet, alpha: 0.78, life: 0.3, age: 0,
          });
          const pathLen = Math.max(30, fromCell.y - topY);
          for (let i = 0; i < 4; i += 1) {
            const ry = fromCell.y - (pathLen * (i + 0.45)) / 4.2;
            pushRing({
              shape: "ellipse", x: span.cx, y: ry,
              r0: 6, r1: Math.min(54, span.w * 0.42), ratioY: 0.3,
              color: i % 2 === 0 ? cWhiteViolet : cViolet,
              lineWidth: 2.3, life: 0.36, age: -i * 0.055,
            });
          }
          const emberCount = scaledCount(20);
          for (let i = 0; i < emberCount; i += 1) {
            pushParticle({
              kind: "ember",
              x: span.cx + (Math.random() - 0.5) * span.w * 0.58,
              y: topY + Math.random() * pathLen,
              vx: (Math.random() - 0.5) * 34,
              vy: -18 - Math.random() * 42,
              size: 1.5 + Math.random() * 2.2,
              color: Math.random() > 0.35 ? cViolet : cWhiteViolet,
              life: 0.7 + Math.random() * 0.45,
              age: 0,
              alpha: 0.9,
              sway: 26,
              swayFreq: 5 + Math.random() * 5,
              phase: Math.random() * Math.PI * 2,
              drag: 0.985,
            });
          }
          const koRows = new Set(ev.koRows || []);
          (ev.targetRows || []).forEach((tRow) => {
            const tc = layout.cell(ev.lane, tRow);
            if (!tc) return;
            spawnBurst(tc.cx, tc.cy, 10, {
              kind: "spark", color: cWhiteViolet, altColor: cViolet,
              speedMin: 60, speedMax: 195, gravity: 180, lifeMin: 0.35, lifeMax: 0.68,
            });
            pushFloat(tc.cx, tc.y + tc.h * 0.32, koRows.has(tRow) ? "KO!" : "-2 PIERCE", vdRgba(koRows.has(tRow) ? cAmber : cViolet, 1), floatBg, 0.82, 34);
          });
          bumpShake("md");
        } else if (ev.kind === "deploy") {
          const cell = layout.cell(ev.lane, ev.row);
          if (!cell) return;
          const dc = ev.unit === "railgun" ? cViolet : (ev.unit === "aegis" ? cTeal : (ev.unit === "barrier" ? cCyan : cGreen));
          pushRing({
            shape: "hex", x: cell.cx, y: cell.cy,
            r0: Math.min(cell.w, cell.h) * 0.64, r1: Math.min(cell.w, cell.h) * 0.28,
            color: dc, fillAlpha: 0.16, lineWidth: 2.2, life: 0.42, age: 0, rot: 0.25, spin: -0.35,
          });
          if (ev.unit === "barrier" || ev.unit === "aegis") {
            pushRing({
              shape: "hex", x: cell.cx, y: cell.cy,
              r0: Math.min(cell.w, cell.h) * 0.26, r1: Math.min(cell.w, cell.h) * 0.68,
              color: dc, fillAlpha: 0.08, lineWidth: 1.6, life: 0.48, age: -0.05, rot: 0, spin: 0.28,
            });
          } else {
            pushRing({
              shape: "circle", x: cell.cx, y: cell.cy,
              r0: 8, r1: Math.min(cell.w, cell.h) * 0.56,
              color: cGold, lineWidth: 1.4, life: 0.42, age: 0.03,
            });
          }
          spawnBurst(cell.cx, cell.y + cell.h * 0.72, 10, {
            kind: "ember", color: dc, altColor: cGold,
            angleMin: Math.PI * 1.1, angleMax: Math.PI * 1.9,
            speedMin: 22, speedMax: 78, jitterX: cell.w * 0.42, jitterY: 6,
            lifeMin: 0.35, lifeMax: 0.65, sizeMin: 1.4, sizeMax: 2.6,
          });
        } else if (ev.kind === "repair") {
          const vb = layout.vaultRect();
          if (!vb) return;
          pushRing({
            shape: "ellipse", x: vb.cx, y: vb.y + 4,
            r0: 24, r1: vb.w * 0.58, ratioY: 0.2,
            color: cGreen, lineWidth: 2.4, life: 0.58, age: 0,
          });
          pushFlash({
            kind: "rect", x: vb.cx, y: vb.y - 6, w: vb.w, h: vb.h + 12,
            color: cGreen, alpha: 0.3, life: 0.54, age: 0,
          });
          spawnBurst(vb.cx, vb.y + 8, 22, {
            kind: "ember", color: cGreen, altColor: cTeal,
            angleMin: Math.PI * 1.12, angleMax: Math.PI * 1.88,
            speedMin: 38, speedMax: 105, jitterX: vb.w * 0.76, jitterY: 8,
            lifeMin: 0.58, lifeMax: 1.0, sizeMin: 1.8, sizeMax: 3.1, sway: 20,
          });
          pushFloat(vb.cx, vb.y + 6, `+${ev.diff || 3} HP`, vdRgba(cGreen, 1), floatBg, 0.9, 34);
        } else if (ev.kind === "vault_hit") {
          const vb = layout.vaultRect();
          const span = layout.laneSpan(ev.lane);
          const hx = span ? span.cx : (vb ? vb.cx : layout.w * 0.5);
          const hy = vb ? vb.y + 4 : layout.h - 28;
          pushRing({
            shape: "ellipse", x: hx, y: hy,
            r0: 12, r1: Math.max(85, (vb ? vb.w * 0.42 : 120)), ratioY: 0.28,
            color: cRed, lineWidth: 2.8, life: 0.48, age: 0,
          });
          pushFlash({ kind: "circle", x: hx, y: hy, r0: 10, r1: 72, color: cRed, alpha: 0.5, life: 0.38, age: 0 });
          spawnBurst(hx, hy, 18, {
            kind: "spark", color: cRed, altColor: cAmber,
            angleMin: Math.PI * 1.05, angleMax: Math.PI * 1.95,
            speedMin: 80, speedMax: 240, gravity: 420, jitterX: 28,
            lifeMin: 0.32, lifeMax: 0.65, sizeMin: 1.6, sizeMax: 3,
          });
          pushFloat(hx, hy - 8, `-${ev.dmg || 1} HP`, vdRgba(cRed, 1), floatBg, 0.85, 36);
          bumpShake("md");
        } else if (ev.kind === "clash") {
          const cell = layout.cell(ev.lane, ev.row);
          if (!cell) return;
          const isShield = ev.blockerKind === "barrier" || ev.blockerKind === "aegis";
          if (isShield) {
            const sc = ev.blockerKind === "aegis" ? cTeal : cCyan;
            pushRing({
              shape: "hex", x: cell.cx, y: cell.cy,
              r0: Math.min(cell.w, cell.h) * 0.24, r1: Math.min(cell.w, cell.h) * 0.64,
              color: sc, fillAlpha: 0.26, lineWidth: 2.6, life: 0.4, age: 0, rot: 0, spin: 0.14,
            });
            pushFloat(cell.cx, cell.y + cell.h * 0.3, ev.blocked ? "BLOCK" : `-${ev.dmg}`, vdRgba(sc, 1), floatBg, 0.72, 26);
          } else {
            pushFloat(cell.cx, cell.y + cell.h * 0.3, `-${ev.dmg}`, vdRgba(cAmber, 1), floatBg, 0.68, 24);
          }
          pushFlash({ kind: "circle", x: cell.cx, y: cell.cy, r0: 6, r1: 32, color: isShield ? cCyan : cAmber, alpha: 0.45, life: 0.26, age: 0 });
          spawnBurst(cell.cx, cell.cy, 10, {
            kind: "spark", color: cAmber, altColor: isShield ? cCyan : cGold,
            speedMin: 50, speedMax: 160, gravity: 320,
            bounceY: cell.y + cell.h - 4, restitution: 0.4,
            lifeMin: 0.25, lifeMax: 0.46, sizeMin: 1.4, sizeMax: 2.4,
          });
        } else if (ev.kind === "enemy_advance") {
          const fromC = layout.cell(ev.lane, ev.fromRow);
          const toC = layout.cell(ev.lane, ev.toRow);
          if (!fromC || !toC) return;
          pushBeam({
            x: fromC.cx, y1: fromC.cy, y2: toC.cy, travel: true,
            width: 2.2, life: 0.32, age: 0, coreAlpha: 0.45,
            glowColor: ev.enemyKind === "juggernaut" ? cAmber : cRed,
            midColor: cRed,
            coreColor: { r: 254, g: 226, b: 226, a: 1 },
          });
        } else if (ev.kind === "juggernaut_spawn") {
          const cell = layout.cell(ev.lane, ev.row);
          if (!cell) return;
          pushRing({
            shape: "ellipse", x: cell.cx, y: cell.y + cell.h * 0.72,
            r0: 10, r1: cell.w * 0.92, ratioY: 0.36,
            color: cRed, lineWidth: 3.2, life: 0.62, age: 0,
          });
          pushRing({
            shape: "ellipse", x: cell.cx, y: cell.y + cell.h * 0.72,
            r0: 8, r1: cell.w * 0.72, ratioY: 0.36,
            color: cAmber, lineWidth: 2, life: 0.52, age: -0.07,
          });
          pushFlash({ kind: "circle", x: cell.cx, y: cell.cy, r0: 12, r1: cell.w * 0.68, color: cRed, alpha: 0.36, life: 0.42, age: 0 });
          spawnBurst(cell.cx, cell.y + cell.h * 0.76, 16, {
            kind: "dust", color: toneColor({ r: 148, g: 120, b: 108, a: 1 }, { r: 120, g: 92, b: 82, a: 1 }),
            altColor: cAmber,
            angleMin: Math.PI * 1.0, angleMax: Math.PI * 2.0,
            speedMin: 35, speedMax: 120, jitterX: cell.w * 0.5, jitterY: 6,
            lifeMin: 0.45, lifeMax: 0.85, sizeMin: 2.4, sizeMax: 4.4, alpha: 0.55,
          });
          spawnBurst(cell.cx, cell.y + cell.h * 0.65, 8, {
            kind: "spark", color: cAmber, altColor: cRed,
            angleMin: Math.PI * 1.05, angleMax: Math.PI * 1.95,
            speedMin: 60, speedMax: 165, gravity: 320, lifeMin: 0.3, lifeMax: 0.55,
          });
          bumpShake("md");
        } else if (ev.kind === "vault_stage_clear") {
          const vb = layout.vaultRect();
          if (!vb) return;
          pushRing({
            shape: "ellipse", x: vb.cx, y: vb.cy,
            r0: 28, r1: vb.w * 0.66, ratioY: 0.22,
            color: cGold, lineWidth: 2.2, life: 0.68, age: 0,
          });
          spawnBurst(vb.cx, vb.y + 8, 16, {
            kind: "ember", color: cGold, altColor: cGreen,
            angleMin: Math.PI * 1.1, angleMax: Math.PI * 1.9,
            speedMin: 30, speedMax: 85, jitterX: vb.w * 0.78, lifeMin: 0.55, lifeMax: 0.98,
          });
        }
      });
      if (shakeLevel) vdTriggerBoardShake(boardEl, shakeLevel);
      ensureLoop();
    };

    const redrawBg = (forceTheme) => {
      if (destroyed || is3dActive()) return;
      if (isHidden()) {
        bgRedrawPending = true;
        return;
      }
      if (forceTheme) {
        const nextPal = vdReadThemePalette(boardEl);
        if (nextPal.signature === palette.signature) return;
        palette = nextPal;
      }
      lastLayout = vdRenderProceduralBg(bgCanvas, bgCtx, boardEl, palette);
      if (!vdPrefersReducedMotion()) initAmbientDust();
      bgRedrawPending = false;
    };

    const scheduleBgRedraw = (forceTheme = false) => {
      if (destroyed) return;
      if (resizeTimer !== null) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        resizeTimer = null;
        redrawBg(forceTheme);
      }, 110);
    };

    // ResizeObserver with window.resize fallback
    let resizeObs = null;
    const onWinResize = () => scheduleBgRedraw(false);
    try {
      if (typeof ResizeObserver === "function") {
        resizeObs = new ResizeObserver(() => scheduleBgRedraw(false));
        resizeObs.observe(boardEl);
      } else if (typeof window !== "undefined" && window.addEventListener) {
        window.addEventListener("resize", onWinResize);
      }
    } catch (_) {}

    // Theme MutationObserver on documentElement & body
    let mutObs = null;
    try {
      if (typeof MutationObserver === "function") {
        mutObs = new MutationObserver(() => redrawBg(true));
        const obsOpts = { attributes: true, attributeFilter: ["class", "data-ci-theme", "data-theme", "data-work-theme", "style"] };
        if (document.documentElement) mutObs.observe(document.documentElement, obsOpts);
        if (document.body) mutObs.observe(document.body, obsOpts);
      }
    } catch (_) {}

    // Media query listeners: color scheme & reduced motion
    let schemeMql = null;
    let motionMql = null;
    const onSchemeChange = () => redrawBg(true);
    const onMotionChange = () => {
      syncCanvasFxClass();
      if (vdPrefersReducedMotion()) {
        clearFxAll();
      } else {
        initAmbientDust();
        ensureLoop();
      }
    };
    const bindMql = (mql, fn) => {
      if (!mql) return;
      try {
        if (typeof mql.addEventListener === "function") mql.addEventListener("change", fn);
        else if (typeof mql.addListener === "function") mql.addListener(fn);
      } catch (_) {}
    };
    const unbindMql = (mql, fn) => {
      if (!mql) return;
      try {
        if (typeof mql.removeEventListener === "function") mql.removeEventListener("change", fn);
        else if (typeof mql.removeListener === "function") mql.removeListener(fn);
      } catch (_) {}
    };
    try {
      if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
        schemeMql = window.matchMedia("(prefers-color-scheme: light)");
        motionMql = window.matchMedia("(prefers-reduced-motion: reduce)");
        bindMql(schemeMql, onSchemeChange);
        bindMql(motionMql, onMotionChange);
      }
    } catch (_) {}

    // visibilitychange protection
    const onVisibility = () => {
      if (isHidden()) {
        stopLoop();
        clearFxAll();
      } else {
        if (bgRedrawPending) redrawBg(false);
        if (canRunLoop()) {
          initAmbientDust();
          ensureLoop();
        }
      }
    };
    try {
      if (typeof document !== "undefined" && document.addEventListener) {
        document.addEventListener("visibilitychange", onVisibility);
      }
    } catch (_) {}

    // Desktop cursor specular sheen (disabled on touch)
    const sheenEnabled = isDesktopPointer();
    const onPointerMove = (e) => {
      if (destroyed || !fxCtx || !sheenEnabled || vdPrefersReducedMotion() || isHidden() || is3dActive()) return;
      if (e && e.pointerType === "touch") return;
      const rect = boardEl.getBoundingClientRect ? boardEl.getBoundingClientRect() : null;
      if (!rect) return;
      const nx = e.clientX - rect.left;
      const ny = e.clientY - rect.top;
      if (!sheen.inside) {
        sheen.x = nx;
        sheen.y = ny;
      }
      sheen.tx = nx;
      sheen.ty = ny;
      sheen.targetAlpha = 1;
      sheen.inside = true;
      ensureLoop();
    };
    const onPointerLeave = () => {
      if (destroyed || !fxCtx) return;
      sheen.targetAlpha = 0;
      sheen.inside = false;
      hoverState = null;
      if (vdPrefersReducedMotion()) clearFxCanvas();
    };
    try {
      if (sheenEnabled && boardEl.addEventListener) {
        boardEl.addEventListener("pointermove", onPointerMove);
        boardEl.addEventListener("pointerleave", onPointerLeave);
      }
    } catch (_) {}

    // Start low-power ambient dust & pulse loop in 2D mode when allowed
    syncCanvasFxClass();
    if (canRunLoop()) {
      initAmbientDust();
      ensureLoop();
    }

    const destroy = () => {
      if (destroyed) return;
      destroyed = true;
      if (resizeTimer !== null) { clearTimeout(resizeTimer); resizeTimer = null; }
      vdClearBoardShake();
      clearFxAll();
      try { if (boardEl.classList) boardEl.classList.remove("has-canvas-fx"); } catch (_) {}
      if (resizeObs && typeof resizeObs.disconnect === "function") {
        try { resizeObs.disconnect(); } catch (_) {}
      } else if (typeof window !== "undefined" && window.removeEventListener) {
        try { window.removeEventListener("resize", onWinResize); } catch (_) {}
      }
      if (mutObs && typeof mutObs.disconnect === "function") {
        try { mutObs.disconnect(); } catch (_) {}
      }
      unbindMql(schemeMql, onSchemeChange);
      unbindMql(motionMql, onMotionChange);
      try {
        if (typeof document !== "undefined" && document.removeEventListener) {
          document.removeEventListener("visibilitychange", onVisibility);
        }
        if (sheenEnabled && boardEl.removeEventListener) {
          boardEl.removeEventListener("pointermove", onPointerMove);
          boardEl.removeEventListener("pointerleave", onPointerLeave);
        }
      } catch (_) {}
    };

    return {
      emitTurnEvents,
      setHoverTarget,
      scheduleBgRedraw,
      isLoopRunning: () => rafId !== null,
      getStats: () => ({
        dust: ambientDust.length,
        particles: particles.length,
        rings: rings.length,
        beams: beams.length,
        flashes: flashes.length,
        floats: floats.length,
      }),
      destroy,
    };
  };

  const vdPlayTurnSequence = (boardEl, phases, opts) => {
    vdCancelPlayback();
    vdPlaybackActive = true;
    const sameExam = Boolean(opts && opts.sameExam);
    const stageCleared = Boolean(opts && opts.stageCleared);
    const onComplete = (opts && typeof opts.onComplete === "function") ? opts.onComplete : () => {};
    let measuredPitch = 78;
    try {
      const sampleCell = boardEl && boardEl.querySelector ? boardEl.querySelector(".vd-cell") : null;
      if (sampleCell && sampleCell.getBoundingClientRect) {
        const ch = sampleCell.getBoundingClientRect().height;
        if (ch >= 40) measuredPitch = Math.round(ch);
      }
    } catch (_) {}

    let offsetMs = 0;
    (phases || []).forEach((ph) => {
      const tId = setTimeout(() => {
        const liveDom = document.getElementById("vd-board-dom") || document.getElementById("vd-board-wrap") || boardEl;
        if (!liveDom) return;
        liveDom.innerHTML = vdBuildBoardHtml(ph.snap, {
          queue: [],
          activeTool: vdActiveTool,
          remAp: 0,
          canFreezeAct: false,
          turnFx: ph.fx,
          cellPitch: measuredPitch,
          phaseLabel: ph.label,
          phaseTone: ph.tone || "",
          isPlayback: true,
        });
        if (vd3dArena) {
          vd3dArena.exam = ph.snap;
          vd3dArena.meta = { ...vd3dArena.meta, queue: [], interactive: false };
          vd3dCtrl?.updateState(vd3dArena.exam, vd3dArena.meta);
          vd3dCtrl?.playFx?.(ph.fx?.fxEvents, { ...ph.fx, duration: ph.dur });
        }
        if (vdCanvasCtrl && ph.fx && ph.fx.fxEvents && ph.fx.fxEvents.length) {
          vdCanvasCtrl.emitTurnEvents(ph.fx.fxEvents);
        }
        (ph.sfx || []).forEach((kind) => vdPlaySfx(kind));
      }, offsetMs);
      vdPlaybackTimers.push(tId);
      offsetMs += ph.dur;
    });

    if (stageCleared && !sameExam) {
      const clearTimer = setTimeout(() => {
        const liveBoard = document.getElementById("vd-board-dom") || document.getElementById("vd-board-wrap") || boardEl;
        if (liveBoard) {
          const overlay = document.createElement("div");
          overlay.className = "vd-stage-clear-banner";
          overlay.setAttribute("role", "status");
          overlay.innerHTML = `<div class="vd-stage-clear-title">STAGE BERSIH</div><div class="vd-stage-clear-sub">PERTAHANAN SUKSES</div>`;
          liveBoard.appendChild(overlay);
        }
        if (vdCanvasCtrl) vdCanvasCtrl.emitTurnEvents([{ kind: "vault_stage_clear" }]);
        vd3dCtrl?.triggerFx?.({ kind: "vault_stage_clear" });
        vdPlaySfx("stage_clear");
      }, offsetMs);
      vdPlaybackTimers.push(clearTimer);
      offsetMs += 550;
    }

    const finalTimer = setTimeout(() => {
      vdCancelPlayback();
      onComplete();
    }, offsetMs + 40);
    vdPlaybackTimers.push(finalTimer);
  };

  const VD_DEFENDER_SPECS = {
    sentinel: {
      label: "Sentinel", cost: 1, maxHp: 2, dmg: 2, piercing: false, role: "D2",
      cardCls: "vd-defender", modeCls: "is-sentinel", modeText: "Mode: Pasang Sentinel",
      hintText: "Alat Sentinel aktif: sorot & klik ubin kosong B0–B2 untuk pasang turret (1 AP · HP 2 · DMG 2).",
    },
    barrier: {
      label: "Barrier", cost: 1, maxHp: 5, dmg: 0, piercing: false, role: "BLK",
      cardCls: "vd-defender-barrier", modeCls: "is-barrier", modeText: "Mode: Pasang Barrier",
      hintText: "Alat Barrier aktif: sorot & klik ubin kosong B0–B2 untuk pasang tameng (1 AP · HP 5 · Blokir).",
    },
    aegis: {
      label: "Aegis", cost: 1, maxHp: 4, dmg: 1, piercing: false, role: "D1·B",
      cardCls: "vd-defender-aegis", modeCls: "is-aegis", modeText: "Mode: Pasang Aegis",
      hintText: "Alat Aegis aktif: sorot & klik ubin kosong B0–B2 untuk benteng aktif (1 AP · HP 4 · Blokir + DMG 1).",
    },
    railgun: {
      label: "Railgun", cost: 2, maxHp: 2, dmg: 2, piercing: true, role: "P2",
      cardCls: "vd-defender-railgun", modeCls: "is-railgun", modeText: "Mode: Pasang Railgun",
      hintText: "Alat Railgun aktif: sorot & klik ubin kosong B0–B2 (2 AP · HP 2 · DMG 2 menembus SEMUA musuh di jalur).",
    },
  };

  const vdIsDeployUnit = (unit) => Object.prototype.hasOwnProperty.call(VD_DEFENDER_SPECS, unit);

  const vdActionCost = (act) => {
    if (!act) return 0;
    if (act.type === "repair") return 2;
    if (act.type === "deploy") return (VD_DEFENDER_SPECS[act.unit] && VD_DEFENDER_SPECS[act.unit].cost) || 1;
    if (act.type === "strike") return 1;
    return 0;
  };

  const vdUndoLastAction = (queue) => {
    if (!Array.isArray(queue) || !queue.length) return null;
    return queue.pop();
  };

  const vdEnemyLabel = (kind) => (kind === "juggernaut" ? "Juggernaut" : (kind === "breaker" ? "Breaker" : "Intruder"));

  const vdHoverActionFromCell = (cell, lane, row) => {
    if (!cell || !cell.dataset || !cell.dataset.vdCellAct) return null;
    const act = cell.dataset.vdCellAct;
    if (act === "strike") return { type: "strike", lane: Number(lane) };
    if (act === "deploy" && vdIsDeployUnit(vdActiveTool)) {
      return { type: "deploy", unit: vdActiveTool, lane: Number(lane), row: Number(row) };
    }
    return null;
  };

  const vdEstimateTurnPreview = (examLike, queue, hoverAction = null) => {
    const safeExam = examLike || {};
    const maxAp = Number(safeExam.ap_per_turn || 2);
    const maxVaultHp = Number(safeExam.max_vault_hp || 10);
    const qList = Array.isArray(queue) ? queue : [];
    const gridRows = Number(safeExam.grid_rows || 4);
    const gridLanes = Number(safeExam.grid_lanes || 3);
    const usedAp = qList.reduce((sum, act) => sum + vdActionCost(act), 0);
    let simVaultHp = Number(safeExam.vault_hp || 0);
    const simEnemies = (safeExam.active_enemies || []).map((e) => ({
      ...e,
      id: e.id || `E-${e.lane}-${e.row}`,
      lane: Number(e.lane),
      row: Number(e.row),
      hp: Number(e.hp || 0),
      initialHp: Number(e.hp || 0),
      hitByStrike: false,
      hitByQueuedStrike: false,
      hitByDefender: false,
    }));
    const simDefs = (safeExam.defenders || []).map((d) => ({
      ...d,
      lane: Number(d.lane),
      row: Number(d.row),
      hp: Number(d.hp || 0),
      isHover: false,
    }));
    const deployedUnits = [];
    const strikeHits = [];
    const queuedStrikeTargetIds = new Set();
    const queuedStrikeCells = [];
    const queuedStrikeCellSet = new Set();
    let repairGain = 0;
    let repairUsed = Boolean(safeExam.repair_used_in_stage);
    let hoverAp = 0;
    let hoverApplied = false;

    const applyAction = (act, isHover) => {
      if (!act) return;
      if (act.type === "strike") {
        const lane = Number(act.lane);
        if (!Number.isInteger(lane) || lane < 0 || lane >= gridLanes) return;
        const alive = simEnemies.filter((e) => e.hp > 0 && e.lane === lane);
        if (!alive.length) {
          strikeHits.push({ lane, row: null, enemyId: null, enemyName: null, hpBefore: 0, hpAfter: 0, defeated: false, isHover });
          return;
        }
        const target = alive.reduce((best, cur) => (cur.row < best.row ? cur : best));
        const hpBefore = target.hp;
        target.hp -= 3;
        target.hitByStrike = true;
        if (!isHover) {
          target.hitByQueuedStrike = true;
          if (target.id) queuedStrikeTargetIds.add(target.id);
          const ck = `${lane}:${target.row}`;
          if (!queuedStrikeCellSet.has(ck)) {
            queuedStrikeCellSet.add(ck);
            queuedStrikeCells.push({ lane, row: target.row, enemyId: target.id });
          }
        }
        strikeHits.push({
          lane, row: target.row, enemyId: target.id, enemyName: vdEnemyLabel(target.kind),
          hpBefore, hpAfter: Math.max(0, target.hp), defeated: target.hp <= 0, isHover,
        });
      } else if (act.type === "deploy") {
        const unit = vdIsDeployUnit(act.unit) ? act.unit : "sentinel";
        const lane = Number(act.lane);
        const row = Number(act.row);
        if (!Number.isInteger(lane) || lane < 0 || lane >= gridLanes) return;
        if (!Number.isInteger(row) || row < 0 || row > gridRows - 2) return;
        const occupied = simDefs.some((d) => d.lane === lane && d.row === row)
          || simEnemies.some((e) => e.hp > 0 && e.lane === lane && e.row === row);
        if (occupied) return;
        simDefs.push({ id: `PRV-${lane}-${row}-${simDefs.length}`, kind: unit, lane, row, hp: VD_DEFENDER_SPECS[unit].maxHp, isHover });
        deployedUnits.push({ unit, label: VD_DEFENDER_SPECS[unit].label, lane, row, isHover });
      } else if (act.type === "repair") {
        if (repairUsed) return;
        repairUsed = true;
        const before = simVaultHp;
        simVaultHp = Math.min(maxVaultHp, simVaultHp + 3);
        repairGain += (simVaultHp - before);
      }
    };

    qList.forEach((act) => applyAction(act, false));
    if (hoverAction && !qList.some((a) => hoverAction.type === "deploy" && a.type === "deploy" && Number(a.lane) === Number(hoverAction.lane) && Number(a.row) === Number(hoverAction.row))) {
      const hCost = vdActionCost(hoverAction);
      const validRepair = hoverAction.type !== "repair" || (!repairUsed && simVaultHp < maxVaultHp);
      const validDeploy = hoverAction.type !== "deploy" || (
        Number(hoverAction.row) <= gridRows - 2
        && !simDefs.some((d) => d.lane === Number(hoverAction.lane) && d.row === Number(hoverAction.row))
        && !simEnemies.some((e) => e.hp > 0 && e.lane === Number(hoverAction.lane) && e.row === Number(hoverAction.row))
      );
      if (hCost > 0 && usedAp + hCost <= maxAp && validRepair && validDeploy) {
        const beforeLen = strikeHits.length + deployedUnits.length + repairGain;
        applyAction(hoverAction, true);
        if (strikeHits.length + deployedUnits.length + repairGain > beforeLen) {
          hoverAp = hCost;
          hoverApplied = true;
        }
      }
    }

    const defenderHits = [];
    simDefs.forEach((d) => {
      const spec = VD_DEFENDER_SPECS[d.kind];
      if (!spec || spec.dmg <= 0) return;
      const alive = simEnemies.filter((e) => e.hp > 0 && e.lane === d.lane && e.row >= d.row);
      if (!alive.length) return;
      if (spec.piercing) {
        alive.sort((a, b) => a.row - b.row).forEach((target) => {
          const hpBefore = target.hp;
          target.hp -= spec.dmg;
          target.hitByDefender = true;
          defenderHits.push({
            unit: d.kind, label: spec.label, lane: d.lane, fromRow: d.row, row: target.row,
            enemyId: target.id, enemyName: vdEnemyLabel(target.kind),
            dmg: spec.dmg, hpBefore, hpAfter: Math.max(0, target.hp), defeated: target.hp <= 0,
            isHover: d.isHover, piercing: true,
          });
        });
      } else {
        const target = alive.reduce((best, cur) => (cur.row < best.row ? cur : best));
        const hpBefore = target.hp;
        target.hp -= spec.dmg;
        target.hitByDefender = true;
        defenderHits.push({
          unit: d.kind, label: spec.label, lane: d.lane, fromRow: d.row, row: target.row,
          enemyId: target.id, enemyName: vdEnemyLabel(target.kind),
          dmg: spec.dmg, hpBefore, hpAfter: Math.max(0, target.hp), defeated: target.hp <= 0,
          isHover: d.isHover, piercing: false,
        });
      }
    });

    const enemyOutcomes = simEnemies
      .filter((e) => e.hitByStrike || e.hitByDefender)
      .map((e) => ({
        id: e.id, name: vdEnemyLabel(e.kind), lane: e.lane, row: e.row,
        hpBefore: e.initialHp, hpAfter: Math.max(0, e.hp), defeated: e.hp <= 0,
        hitByStrike: e.hitByStrike, hitByDefender: e.hitByDefender,
      }));

    return {
      usedAp, hoverAp, projectedAp: usedAp + hoverAp, maxAp,
      deployedUnits, strikeHits, defenderHits, enemyOutcomes, repairGain,
      queuedStrikeTargetIds, queuedStrikeCells,
      defeatedCount: enemyOutcomes.filter((e) => e.defeated).length,
      hoverApplied,
      hasContent: qList.length > 0 || hoverApplied,
    };
  };

  const vdRenderTurnPreviewHtml = (preview) => {
    if (!preview.hasContent) {
      return '<p class="vd-preview-placeholder">Arahkan kursor ke jalur atau ubin untuk melihat estimasi giliran.</p>';
    }
    const chips = [];
    preview.deployedUnits.forEach((d) => {
      chips.push(`<span class="vd-preview-chip is-deploy${d.isHover ? " is-hover" : ""}">${d.isHover ? "Arahkan: " : ""}${esc(d.label)} J${esc(d.lane)}·B${esc(d.row)}</span>`);
    });
    if (preview.repairGain > 0) {
      chips.push(`<span class="vd-preview-chip is-heal">Repair +${esc(preview.repairGain)} HP</span>`);
    }
    const emptyStrikes = preview.strikeHits.filter((h) => !h.enemyId);
    emptyStrikes.forEach((h) => {
      chips.push(`<span class="vd-preview-chip${h.isHover ? " is-hover" : ""}">Strike J${esc(h.lane)}: kosong</span>`);
    });
    preview.enemyOutcomes.forEach((o) => {
      const src = o.hitByStrike && o.hitByDefender ? "Strike+Unit" : (o.hitByStrike ? "Strike" : "Unit");
      const status = o.defeated ? "KO" : `sisa ${o.hpAfter}/${o.hpBefore} HP`;
      chips.push(`<span class="vd-preview-chip${o.defeated ? " is-ko" : ""}">${esc(src)} → ${esc(o.name)} J${esc(o.lane)}·B${esc(o.row)}: ${esc(status)}</span>`);
    });
    const apTxt = preview.hoverAp > 0
      ? `AP: ${esc(preview.usedAp)} (+${esc(preview.hoverAp)} preview) / ${esc(preview.maxAp)}`
      : `AP terpakai: ${esc(preview.usedAp)} / ${esc(preview.maxAp)}`;
    return `
      <div class="vd-preview-head">
        <span>Estimasi Giliran &middot; ${apTxt}${preview.defeatedCount ? ` &middot; ${esc(preview.defeatedCount)} KO` : ""}</span>
        <span class="vd-preview-badge">Simulasi Lokal &middot; Server Otoritatif</span>
      </div>
      ${chips.length ? `<div class="vd-preview-items">${chips.join("")}</div>` : ""}`;
  };

  const vdEnemyMaxHp = (kind, stage, curHp) => {
    const s = Number(stage || 1);
    const hp = Number(curHp || 0);
    if (kind === "juggernaut") return Math.max(hp, 6 + Math.max(0, s - 3));
    if (kind === "breaker") return Math.max(hp, 4 + Math.floor(s / 2));
    return Math.max(hp, 2 + Math.floor(s / 2));
  };

  const vdDefenderMaxHp = (kind, curHp) => {
    const hp = Number(curHp || 0);
    const spec = VD_DEFENDER_SPECS[kind];
    return Math.max(hp, spec ? spec.maxHp : 2);
  };

  const vdLogMeta = (line) => {
    const s = String(line || "").toLowerCase();
    if (s.includes("menyerang brankas") || s.includes("hancur") || s.includes("waktu ujian")) {
      return { cls: "vd-log-dmg", tag: "Bahaya" };
    }
    if (s.includes("gelombang baru") || s.includes("stage ")) {
      return { cls: "vd-log-wave", tag: "Stage" };
    }
    if (s.includes("pasang ")) {
      return { cls: "vd-log-deploy", tag: "Deploy" };
    }
    if (s.includes("repair brankas") || s.includes("menahan ")) {
      return { cls: "vd-log-def", tag: "Brankas" };
    }
    if (s.includes("strike ") || s.includes("sentinel ") || s.includes("railgun ") || s.includes("aegis ")) {
      return { cls: "vd-log-atk", tag: "Serang" };
    }
    return { cls: "", tag: "Info" };
  };

  const vdSpriteSvg = (kind) => {
    if (kind === "intruder") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <polygon points="24,43 4,18 14,10 24,17 34,10 44,18" fill="#450a0a" stroke="#f87171" stroke-width="1.6" stroke-linejoin="round"/>
        <polygon points="24,40 8,19.5 16,13.5 24,19.5 32,13.5 40,19.5" fill="#991b1b" stroke="#fca5a5" stroke-width="1.1" stroke-linejoin="round"/>
        <polygon points="15,8 20,13 14,15" fill="#fca5a5" opacity="0.85"/>
        <polygon points="33,8 28,13 34,15" fill="#fca5a5" opacity="0.85"/>
        <polygon points="24,35 14,22 24,14 34,22" fill="#dc2626" stroke="#fecdd3" stroke-width="1.1" stroke-linejoin="round"/>
        <polygon points="24,31 19,23 24,19 29,23" fill="#2a0a10" stroke="#fb7185" stroke-width="1"/>
        <polygon class="vd-enemy-core-pulse" points="24,20.2 27.2,23.5 24,26.8 20.8,23.5" fill="#ff4d6d"/>
        <circle cx="24" cy="23.5" r="1.4" fill="#fff1f2"/>
        <line x1="9.5" y1="20" x2="17" y2="24" stroke="#fecdd3" stroke-width="1.2" stroke-linecap="round"/>
        <line x1="38.5" y1="20" x2="31" y2="24" stroke="#fecdd3" stroke-width="1.2" stroke-linecap="round"/>
        <polygon points="19,35 24,42 29,35" fill="#ef4444" opacity="0.72"/>
      </svg>`;
    }
    if (kind === "breaker") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <rect x="3.5" y="9" width="9" height="29" rx="2.5" fill="#3b1208" stroke="#f87171" stroke-width="1.5"/>
        <rect x="35.5" y="9" width="9" height="29" rx="2.5" fill="#3b1208" stroke="#f87171" stroke-width="1.5"/>
        <line x1="5.2" y1="14.5" x2="10.8" y2="14.5" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="5.2" y1="20" x2="10.8" y2="20" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="5.2" y1="25.5" x2="10.8" y2="25.5" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="5.2" y1="31" x2="10.8" y2="31" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="37.2" y1="14.5" x2="42.8" y2="14.5" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="37.2" y1="20" x2="42.8" y2="20" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="37.2" y1="25.5" x2="42.8" y2="25.5" stroke="#fb923c" stroke-width="1.4"/>
        <line x1="37.2" y1="31" x2="42.8" y2="31" stroke="#fb923c" stroke-width="1.4"/>
        <polygon points="12,8 36,8 38,14 38,31 32,37 16,37 10,31 10,14" fill="#7c2d12" stroke="#fdba74" stroke-width="1.6" stroke-linejoin="round"/>
        <polygon points="11,31 20,31 18,43 9,39" fill="#991b1b" stroke="#fbbf24" stroke-width="1.3" stroke-linejoin="round"/>
        <polygon points="37,31 28,31 30,43 39,39" fill="#991b1b" stroke="#fbbf24" stroke-width="1.3" stroke-linejoin="round"/>
        <polygon points="19,31 29,31 24,41" fill="#450a0a" stroke="#f87171" stroke-width="1.1"/>
        <polygon points="15.5,13 32.5,13 34,26 14,26" fill="#431407" stroke="#fde68a" stroke-width="1.2" stroke-linejoin="round"/>
        <circle class="vd-enemy-core-pulse" cx="24" cy="19.5" r="5" fill="#f97316"/>
        <circle cx="24" cy="19.5" r="2.4" fill="#fef3c7"/>
        <line x1="17" y1="19.5" x2="12" y2="19.5" stroke="#fbbf24" stroke-width="1.4"/>
        <line x1="31" y1="19.5" x2="36" y2="19.5" stroke="#fbbf24" stroke-width="1.4"/>
      </svg>`;
    }
    if (kind === "sentinel") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <polygon points="10,40 38,40 42,35 6,35" fill="#042f2e" stroke="#34d399" stroke-width="1" opacity="0.9"/>
        <polygon points="15,12 33,12 39,18 39,34 33,40 15,40 9,34 9,18" fill="#064e3b" stroke="#6ee7b7" stroke-width="1.6" stroke-linejoin="round"/>
        <polygon points="17,15 31,15 35.5,19.5 35.5,32 31,36.5 17,36.5 12.5,32 12.5,19.5" fill="none" stroke="#e7c97a" stroke-width="0.85" opacity="0.65"/>
        <rect x="16.5" y="3.5" width="5.5" height="16.5" rx="2" fill="#0f766e" stroke="#99f6e4" stroke-width="1.3"/>
        <rect x="26" y="3.5" width="5.5" height="16.5" rx="2" fill="#0f766e" stroke="#99f6e4" stroke-width="1.3"/>
        <rect x="17" y="2.8" width="4.5" height="3.2" rx="1" fill="#ccfbf1"/>
        <rect x="26.5" y="2.8" width="4.5" height="3.2" rx="1" fill="#ccfbf1"/>
        <circle cx="24" cy="26" r="10" fill="#065f46" stroke="#5eead4" stroke-width="1.6"/>
        <g class="vd-sentinel-radar">
          <circle cx="24" cy="26" r="7.2" fill="none" stroke="#6ee7b7" stroke-width="1.2" stroke-dasharray="6 8" opacity="0.9"/>
          <line x1="24" y1="26" x2="24" y2="18.8" stroke="#a7f3d0" stroke-width="1.5" stroke-linecap="round"/>
        </g>
        <circle cx="24" cy="26" r="4.4" fill="#064e3b" stroke="#34d399" stroke-width="1.2"/>
        <circle cx="24" cy="26" r="2.2" fill="#d1fae5"/>
      </svg>`;
    }
    if (kind === "barrier") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <rect x="4" y="37" width="40" height="5" rx="2.2" fill="#082f49" stroke="#e7c97a" stroke-width="0.95" opacity="0.9"/>
        <g class="vd-barrier-arc">
          <path d="M8 15 Q24 2 40 15" fill="none" stroke="#e0f2fe" stroke-width="2.4" stroke-linecap="round" opacity="0.95"/>
          <path d="M5.5 21 Q24 6.5 42.5 21" fill="none" stroke="#38bdf8" stroke-width="3.2" stroke-linecap="round"/>
          <path d="M10 25 Q24 14 38 25" fill="none" stroke="#67e8f9" stroke-width="2" stroke-linecap="round" opacity="0.88"/>
        </g>
        <rect x="5" y="24.5" width="38" height="12" rx="3" fill="#0c4a6e" stroke="#7dd3fc" stroke-width="1.6"/>
        <rect x="13" y="28.2" width="22" height="4.4" rx="1.5" fill="#0369a1" stroke="#e7c97a" stroke-width="1"/>
        <rect x="4.5" y="19.5" width="8.2" height="19.5" rx="2.5" fill="#075985" stroke="#bae6fd" stroke-width="1.4"/>
        <rect x="35.3" y="19.5" width="8.2" height="19.5" rx="2.5" fill="#075985" stroke="#bae6fd" stroke-width="1.4"/>
        <circle cx="8.6" cy="23.5" r="2.1" fill="#e0f2fe"/>
        <circle cx="39.4" cy="23.5" r="2.1" fill="#e0f2fe"/>
      </svg>`;
    }
    if (kind === "aegis") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <polygon class="vd-aegis-hex-aura" points="24,2.5 43,13.5 43,34.5 24,45.5 5,34.5 5,13.5" fill="rgba(45,212,191,0.08)" stroke="#5eead4" stroke-width="1.1" stroke-dasharray="4 3" opacity="0.85"/>
        <rect x="10" y="38.5" width="28" height="4.2" rx="2" fill="#042f2e" stroke="#e7c97a" stroke-width="0.9"/>
        <g class="vd-aegis-shield">
          <path d="M9 17 L24 7 L39 17 L37 31 L24 41 L11 31 Z" fill="#134e4a" stroke="#2dd4bf" stroke-width="1.9" stroke-linejoin="round"/>
          <path d="M13 19 L24 12 L35 19 L33.5 29.5 L24 36.5 L14.5 29.5 Z" fill="#0f766e" stroke="#e7c97a" stroke-width="1" stroke-linejoin="round"/>
        </g>
        <rect x="20.8" y="4" width="6.4" height="12" rx="2" fill="#115e59" stroke="#99f6e4" stroke-width="1.3"/>
        <circle cx="24" cy="5.2" r="2.1" fill="#f0fdfa"/>
        <polygon points="24,17.5 30.5,23.5 24,29.5 17.5,23.5" fill="#042f2e" stroke="#5eead4" stroke-width="1.3"/>
        <circle cx="24" cy="23.5" r="2.8" fill="#2dd4bf"/>
        <circle cx="24" cy="23.5" r="1.3" fill="#f0fdfa"/>
      </svg>`;
    }
    if (kind === "railgun") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <polygon points="8,41 40,41 43,35 5,35" fill="#1e1b4b" stroke="#e7c97a" stroke-width="1.05"/>
        <polygon points="12,37.5 36,37.5 40,29.5 34,19.5 14,19.5 8,29.5" fill="#3b0764" stroke="#d8b4fe" stroke-width="1.6" stroke-linejoin="round"/>
        <rect x="14.8" y="2.5" width="5.2" height="24.5" rx="1.6" fill="#581c87" stroke="#f3e8ff" stroke-width="1.25"/>
        <rect x="28" y="2.5" width="5.2" height="24.5" rx="1.6" fill="#581c87" stroke="#f3e8ff" stroke-width="1.25"/>
        <line x1="17.4" y1="3" x2="17.4" y2="24" stroke="#e7c97a" stroke-width="0.9" opacity="0.7"/>
        <line x1="30.6" y1="3" x2="30.6" y2="24" stroke="#e7c97a" stroke-width="0.9" opacity="0.7"/>
        <g class="vd-railgun-coil">
          <line x1="20" y1="6.5" x2="28" y2="6.5" stroke="#f5d0fe" stroke-width="2.1" stroke-linecap="round"/>
          <line x1="20" y1="11.5" x2="28" y2="11.5" stroke="#e9d5ff" stroke-width="1.9" stroke-linecap="round"/>
          <line x1="20" y1="16.5" x2="28" y2="16.5" stroke="#c084fc" stroke-width="1.9" stroke-linecap="round"/>
          <line x1="24" y1="1.5" x2="24" y2="25" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" opacity="0.92"/>
        </g>
        <circle cx="24" cy="29.5" r="6.8" fill="#1e1b4b" stroke="#e9d5ff" stroke-width="1.5"/>
        <circle cx="24" cy="29.5" r="3.6" fill="#c084fc"/>
        <circle cx="24" cy="29.5" r="1.6" fill="#ffffff"/>
        <rect x="10" y="34.5" width="28" height="4.5" rx="2" fill="#4c1d95" stroke="#d8b4fe" stroke-width="1.1"/>
      </svg>`;
    }
    if (kind === "juggernaut") {
      return `<svg class="vd-sprite-svg" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
        <circle class="vd-juggernaut-aura" cx="24" cy="24" r="21.5" fill="rgba(244,63,94,0.12)" stroke="#fbbf24" stroke-width="1.2" stroke-dasharray="6 4"/>
        <polygon points="7,4 16,12 10.5,17.5 3,12" fill="#881337" stroke="#fde047" stroke-width="1.4" stroke-linejoin="round"/>
        <polygon points="41,4 32,12 37.5,17.5 45,12" fill="#881337" stroke="#fde047" stroke-width="1.4" stroke-linejoin="round"/>
        <polygon points="18,12 24,5 30,12" fill="#fbbf24" stroke="#450a0a" stroke-width="1" stroke-linejoin="round"/>
        <polygon points="5,13 43,13 44,30 35,44 24,40 13,44 4,30" fill="#4c0519" stroke="#fb7185" stroke-width="1.8" stroke-linejoin="round"/>
        <polygon points="9,16 39,16 39,28 24,35 9,28" fill="#881337" stroke="#fbbf24" stroke-width="1.3" stroke-linejoin="round"/>
        <polygon points="12.5,19 21.5,22 12.5,24.2" fill="#fef08a"/>
        <polygon points="35.5,19 26.5,22 35.5,24.2" fill="#fef08a"/>
        <circle class="vd-enemy-core-pulse" cx="24" cy="26.5" r="5" fill="#f43f5e" stroke="#fde047" stroke-width="1.1"/>
        <circle cx="24" cy="26.5" r="2.2" fill="#fef08a"/>
        <line x1="16" y1="36.5" x2="32" y2="36.5" stroke="#fef08a" stroke-width="2" stroke-linecap="round"/>
        <line x1="19" y1="39.8" x2="29" y2="39.8" stroke="#fda4af" stroke-width="1.4" stroke-linecap="round"/>
      </svg>`;
    }
    return "";
  };

  const vdToolIconSvg = (tool) => {
    if (tool === "strike") {
      return `<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <circle cx="10" cy="10" r="6.5" fill="none" stroke="currentColor" stroke-width="1.6"/>
        <line x1="10" y1="1.5" x2="10" y2="5.2" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>
        <line x1="10" y1="14.8" x2="10" y2="18.5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>
        <line x1="1.5" y1="10" x2="5.2" y2="10" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>
        <line x1="14.8" y1="10" x2="18.5" y2="10" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>
        <polygon points="10,7 12.6,10 10,13 7.4,10" fill="currentColor"/>
      </svg>`;
    }
    if (tool === "sentinel") {
      return `<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <rect x="6.5" y="2" width="2.6" height="7" rx="1" fill="currentColor"/>
        <rect x="10.9" y="2" width="2.6" height="7" rx="1" fill="currentColor"/>
        <polygon points="4,16 16,16 17.5,11 13.5,8.5 6.5,8.5 2.5,11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>
        <circle cx="10" cy="12.5" r="2.2" fill="currentColor"/>
      </svg>`;
    }
    if (tool === "barrier") {
      return `<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <polygon points="10,2 17,6 17,14 10,18 3,14 3,6" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>
        <path d="M6.2 11.2 L10 7.4 L13.8 11.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <line x1="6.5" y1="13.8" x2="13.5" y2="13.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>
      </svg>`;
    }
    if (tool === "aegis") {
      return `<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <path d="M10 2 L16.8 5 L15.8 12.2 L10 17.8 L4.2 12.2 L3.2 5 Z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/>
        <polygon points="10,5.2 12.8,9.8 10,14.2 7.2,9.8" fill="currentColor" opacity="0.88"/>
      </svg>`;
    }
    if (tool === "railgun") {
      return `<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <rect x="5.2" y="2" width="2.4" height="11.5" rx="1" fill="currentColor" opacity="0.85"/>
        <rect x="12.4" y="2" width="2.4" height="11.5" rx="1" fill="currentColor" opacity="0.85"/>
        <line x1="10" y1="1.2" x2="10" y2="14" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
        <polygon points="4,17.5 16,17.5 17.5,13.8 2.5,13.8" fill="currentColor"/>
      </svg>`;
    }
    if (tool === "repair") {
      return `<svg viewBox="0 0 20 20" aria-hidden="true" focusable="false">
        <polygon points="10,1.8 17,5.8 17,14.2 10,18.2 3,14.2 3,5.8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>
        <rect x="8.6" y="5.6" width="2.8" height="8.8" rx="0.8" fill="currentColor"/>
        <rect x="5.6" y="8.6" width="8.8" height="2.8" rx="0.8" fill="currentColor"/>
      </svg>`;
    }
    return "";
  };

  const vdCornerOrnamentsHtml = () => {
    const svg = `<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M2 22 V6 L6 2 H22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M5 17 V8 L8 5 H17" fill="none" stroke="currentColor" stroke-width="1" opacity="0.72"/>
      <polygon points="6,6 9,4 8,8" fill="currentColor" opacity="0.9"/>
    </svg>`;
    return `
      <span class="vd-corner-orn is-tl" aria-hidden="true">${svg}</span>
      <span class="vd-corner-orn is-tr" aria-hidden="true">${svg}</span>
      <span class="vd-corner-orn is-bl" aria-hidden="true">${svg}</span>
      <span class="vd-corner-orn is-br" aria-hidden="true">${svg}</span>`;
  };

  const vdVaultCrownSvg = () => `<svg class="vd-vault-crown" viewBox="0 0 24 14" aria-hidden="true" focusable="false">
    <polygon points="2,12 4,4 9,8 12,2 15,8 20,4 22,12" fill="rgba(231,201,122,0.22)" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/>
    <circle cx="12" cy="1.8" r="1.2" fill="currentColor"/>
    <line x1="3" y1="12.6" x2="21" y2="12.6" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/>
  </svg>`;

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
    const ring2 = statusCls === "is-bad" ? "#fb7185" : (statusCls === "is-warn" ? "#fde047" : "#22d3ee");
    const core = statusCls === "is-bad" ? "#fecaca" : (statusCls === "is-warn" ? "#fef3c7" : "#ecfeff");
    const halo = statusCls === "is-bad" ? "rgba(248,113,113,0.22)" : (statusCls === "is-warn" ? "rgba(251,191,36,0.22)" : "rgba(34,211,238,0.2)");
    return `<svg class="vd-vault-door-svg" viewBox="0 0 56 40" aria-hidden="true" focusable="false">
      <polygon points="10,2 46,2 54,10 54,30 46,38 10,38 2,30 2,10" fill="#090f1f" stroke="#e7c97a" stroke-width="1.5" stroke-linejoin="round"/>
      <polygon points="12,5 44,5 50.5,11.5 50.5,28.5 44,35 12,35 5.5,28.5 5.5,11.5" fill="#101b33" stroke="${accent}" stroke-width="1.2" opacity="0.92"/>
      <rect x="6" y="17.5" width="6.5" height="5" rx="1.2" fill="#e7c97a" opacity="0.9"/>
      <rect x="43.5" y="17.5" width="6.5" height="5" rx="1.2" fill="#e7c97a" opacity="0.9"/>
      <line x1="7" y1="11.5" x2="13.5" y2="11.5" stroke="${ring2}" stroke-width="1.1" opacity="0.65"/>
      <line x1="7" y1="28.5" x2="13.5" y2="28.5" stroke="${ring2}" stroke-width="1.1" opacity="0.65"/>
      <line x1="42.5" y1="11.5" x2="49" y2="11.5" stroke="${ring2}" stroke-width="1.1" opacity="0.65"/>
      <line x1="42.5" y1="28.5" x2="49" y2="28.5" stroke="${ring2}" stroke-width="1.1" opacity="0.65"/>
      <circle cx="28" cy="20" r="14.5" fill="${halo}"/>
      <g class="vd-reactor-ring-outer">
        <circle cx="28" cy="20" r="13.6" fill="none" stroke="${accent}" stroke-width="1.7" stroke-dasharray="9 4.5" stroke-linecap="round"/>
        <circle cx="28" cy="20" r="11.4" fill="none" stroke="#e7c97a" stroke-width="0.9" stroke-dasharray="3 6" opacity="0.82"/>
      </g>
      <g class="vd-reactor-ring-inner">
        <circle cx="28" cy="20" r="9.4" fill="none" stroke="${ring2}" stroke-width="1.6" stroke-dasharray="5.5 3.5" stroke-linecap="round"/>
        <line x1="28" y1="9.2" x2="28" y2="12.6" stroke="${core}" stroke-width="1.3" stroke-linecap="round"/>
        <line x1="28" y1="27.4" x2="28" y2="30.8" stroke="${core}" stroke-width="1.3" stroke-linecap="round"/>
      </g>
      <circle cx="28" cy="20" r="6.8" fill="#071022" stroke="${accent}" stroke-width="1.2"/>
      <circle class="vd-vault-core-glow" cx="28" cy="20" r="4.6" fill="${accent}"/>
      <circle cx="28" cy="20" r="2.3" fill="${core}"/>
    </svg>`;
  };

  const vdEmptyFx = (key = "") => ({
    key,
    strikeLanes: new Set(),
    sentinelLanes: new Set(),
    aegisLanes: new Set(),
    railgunLanes: new Set(),
    hitEnemyIds: new Set(),
    recoilDefenderIds: new Set(),
    advancingEnemyIds: new Set(),
    enemyStepRows: {},
    lungingEnemyIds: new Set(),
    spawnedEnemyIds: new Set(),
    deployedDefenderIds: new Set(),
    hitDefenderIds: new Set(),
    cellFloats: {},
    cellSparks: {},
    vaultFx: "",
    vaultFloat: null,
    vaultSparks: "",
    fxEvents: [],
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
        const strikeTargetRow = candidates.length
          ? Number(candidates.reduce((best, cur) => (Number(cur.row) < Number(best.row) ? cur : best)).row)
          : null;
        let strikeKo = false;
        if (candidates.length) {
          const target = candidates.reduce((best, cur) => (Number(cur.row) < Number(best.row) ? cur : best));
          const tRow = Number(target.row);
          target.hp = Number(target.hp) - 3;
          fx1.cellSparks[`${lane}:${tRow}`] = "strike";
          if (target.hp <= 0) {
            strikeKo = true;
            vdPushCellFloat(fx1, lane, tRow, "KO!", "warn");
            simEnemies = simEnemies.filter((e) => e.id !== target.id);
          } else {
            vdPushCellFloat(fx1, lane, tRow, "-3", "dmg");
            fx1.hitEnemyIds.add(target.id);
          }
        }
        fx1.fxEvents.push({ kind: "strike", lane, targetRow: strikeTargetRow, ko: strikeKo });
      } else if (act.type === "deploy") {
        hasP1 = true;
        p1HasDeploy = true;
        const unit = vdIsDeployUnit(act.unit) ? act.unit : "sentinel";
        const lane = Number(act.lane);
        const row = Number(act.row);
        const occupied = simDefs.some((d) => Number(d.lane) === lane && Number(d.row) === row)
          || simEnemies.some((e) => Number(e.lane) === lane && Number(e.row) === row);
        if (!occupied) {
          const tmpId = `TMP-D-${lane}-${row}-${simDefs.length}`;
          simDefs.push({ id: tmpId, kind: unit, lane, row, hp: VD_DEFENDER_SPECS[unit].maxHp });
          fx1.deployedDefenderIds.add(tmpId);
          fx1.fxEvents.push({ kind: "deploy", unit, lane, row });
        }
      } else if (act.type === "repair") {
        hasP1 = true;
        p1HasRepair = true;
        const before = simVaultHp;
        simVaultHp = Math.min(maxVaultHp, simVaultHp + 3);
        const diff = simVaultHp - before;
        fx1.vaultFx = "vd-fx-vault-heal";
        fx1.vaultFloat = { text: `+${diff || 3} HP`, kind: "heal" };
        fx1.fxEvents.push({ kind: "repair", diff: diff || 3 });
      }
    });
    if (hasP1) {
      phases.push({
        label: "FASE 1 · AKSI",
        tone: "is-warn",
        dur: 340,
        snap: cloneState(),
        fx: fx1,
        sfx: p1HasStrike ? ["strike"] : (p1HasDeploy ? ["deploy"] : (p1HasRepair ? ["repair"] : [])),
      });
      if (p1HasStrike && p1HasDeploy) phases[phases.length - 1].sfx.push("deploy");
      if (p1HasRepair && !phases[phases.length - 1].sfx.includes("repair")) phases[phases.length - 1].sfx.push("repair");
    }

    // Fase 2: Tembakan otomatis Sentinel, Aegis, & Railgun (piercing)
    const fx2 = vdEmptyFx("p2");
    let hasP2 = false;
    const p2Sfx = [];
    const p2Kinds = new Set();
    simDefs.forEach((d) => {
      const dKind = d.kind;
      const dLane = Number(d.lane);
      const dRow = Number(d.row);
      if (dKind === "sentinel") {
        const targets = simEnemies.filter((e) => Number(e.lane) === dLane && Number(e.row) >= dRow);
        if (targets.length) {
          hasP2 = true;
          p2Kinds.add("sentinel");
          if (!p2Sfx.includes("sentinel")) p2Sfx.push("sentinel");
          fx2.sentinelLanes.add(dLane);
          fx2.recoilDefenderIds.add(d.id);
          const target = targets.reduce((best, cur) => (Number(cur.row) < Number(best.row) ? cur : best));
          const tRow = Number(target.row);
          target.hp = Number(target.hp) - 2;
          const senKo = target.hp <= 0;
          fx2.fxEvents.push({ kind: "sentinel", lane: dLane, fromRow: dRow, targetRow: tRow, ko: senKo });
          fx2.cellSparks[`${dLane}:${tRow}`] = "sentinel";
          vdPushCellFloat(fx2, dLane, tRow, senKo ? "KO!" : "-2", senKo ? "warn" : "dmg");
          if (senKo) {
            simEnemies = simEnemies.filter((e) => e.id !== target.id);
          } else {
            fx2.hitEnemyIds.add(target.id);
          }
        }
      } else if (dKind === "aegis") {
        const targets = simEnemies.filter((e) => Number(e.lane) === dLane && Number(e.row) >= dRow);
        if (targets.length) {
          hasP2 = true;
          p2Kinds.add("aegis");
          if (!p2Sfx.includes("aegis")) p2Sfx.push("aegis");
          fx2.aegisLanes.add(dLane);
          fx2.recoilDefenderIds.add(d.id);
          const target = targets.reduce((best, cur) => (Number(cur.row) < Number(best.row) ? cur : best));
          const tRow = Number(target.row);
          target.hp = Number(target.hp) - 1;
          const aegKo = target.hp <= 0;
          fx2.fxEvents.push({ kind: "aegis", lane: dLane, fromRow: dRow, targetRow: tRow, ko: aegKo });
          fx2.cellSparks[`${dLane}:${tRow}`] = "aegis";
          vdPushCellFloat(fx2, dLane, tRow, aegKo ? "KO!" : "-1", aegKo ? "warn" : "dmg");
          if (aegKo) {
            simEnemies = simEnemies.filter((e) => e.id !== target.id);
          } else {
            fx2.hitEnemyIds.add(target.id);
          }
        }
      } else if (dKind === "railgun") {
        const targets = simEnemies
          .filter((e) => Number(e.lane) === dLane && Number(e.row) >= dRow)
          .sort((a, b) => Number(a.row) - Number(b.row));
        if (targets.length) {
          hasP2 = true;
          p2Kinds.add("railgun");
          if (!p2Sfx.includes("railgun")) p2Sfx.push("railgun");
          fx2.railgunLanes.add(dLane);
          fx2.recoilDefenderIds.add(d.id);
          const koRows = [];
          targets.forEach((target) => {
            const tRow = Number(target.row);
            target.hp = Number(target.hp) - 2;
            const rKo = target.hp <= 0;
            fx2.cellSparks[`${dLane}:${tRow}`] = "railgun";
            vdPushCellFloat(fx2, dLane, tRow, rKo ? "KO!" : "-2 PIERCE", rKo ? "warn" : "dmg");
            if (rKo) {
              koRows.push(tRow);
              simEnemies = simEnemies.filter((e) => e.id !== target.id);
            } else {
              fx2.hitEnemyIds.add(target.id);
            }
          });
          fx2.fxEvents.push({
            kind: "railgun",
            lane: dLane,
            fromRow: dRow,
            targetRows: targets.map((t) => Number(t.row)),
            koRows,
          });
        }
      }
    });
    if (hasP2) {
      const p2Label = p2Kinds.size > 1
        ? "FASE 2 · TEMBAKAN UNIT"
        : (p2Kinds.has("railgun") ? "FASE 2 · RAILGUN PIERCE" : (p2Kinds.has("aegis") ? "FASE 2 · AEGIS" : "FASE 2 · SENTINEL"));
      phases.push({
        label: p2Label,
        tone: "is-ok",
        dur: p2Kinds.has("railgun") ? 380 : 320,
        snap: cloneState(),
        fx: fx2,
        sfx: p2Sfx,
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
        fx3.fxEvents.push({ kind: "vault_hit", lane: eLane, dmg: eDmg });
        return;
      }
      const nextRow = eRow - 1;
      const blocker = simDefs.find((d) => Number(d.lane) === eLane && Number(d.row) === nextRow);
      if (blocker) {
        p3Hit = true;
        blocker.hp = Number(blocker.hp) - eDmg;
        const blocked = blocker.hp > 0;
        const isShield = blocker.kind === "barrier" || blocker.kind === "aegis";
        fx3.lungingEnemyIds.add(e.id);
        fx3.cellSparks[`${eLane}:${nextRow}`] = isShield ? "aegis" : "clash";
        fx3.fxEvents.push({ kind: "clash", lane: eLane, row: nextRow, dmg: eDmg, blockerKind: blocker.kind, blocked });
        vdPushCellFloat(fx3, eLane, nextRow, isShield && blocked ? "BLOCK" : `-${eDmg}`, isShield && blocked ? "heal" : "warn");
        if (!blocked) {
          simDefs = simDefs.filter((d) => d.id !== blocker.id);
        } else {
          fx3.hitDefenderIds.add(blocker.id);
        }
        survivors.push(e);
      } else {
        fx3.fxEvents.push({ kind: "enemy_advance", lane: eLane, fromRow: eRow, toRow: nextRow, enemyKind: e.kind });
        fx3.enemyStepRows[e.id] = eRow - nextRow;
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
        label: p3VaultHit ? "FASE 3 · BRANKAS TERHANTAM" : "FASE 3 · MUSUH",
        tone: "is-bad",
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
          if (e.kind === "juggernaut") {
            finalFx.fxEvents.push({ kind: "juggernaut_spawn", lane: Number(e.lane), row: Number(e.row), id: e.id || "" });
          }
        }
      });
      if (stageCleared) {
        finalFx.vaultFx = "vd-fx-vault-heal";
        finalFx.vaultFloat = { text: `Stage ${nextExam.stage}!`, kind: "heal" };
        finalFx.fxEvents.push({ kind: "vault_stage_clear" });
      }
    } else if (stageCleared) {
      finalFx.fxEvents.push({ kind: "vault_stage_clear" });
    }
    finalFx.banner = stageCleared ? "" : (spawnedAny ? "GELOMBANG BARU" : "");
    finalFx.bannerTone = spawnedAny ? "is-warn" : "";
    finalFx.stageChanged = Boolean(nextExam && Number(nextExam.stage || 1) > Number(prevSnap.stage || 1));
    finalFx.stageClearText = stageCleared ? (nextExam ? `STAGE ${nextExam.stage} SIAP` : "PERTAHANAN SUKSES") : "";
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
    const deployToolActive = !isPlayback && vdIsDeployUnit(activeTool);
    const activeDeployCost = deployToolActive ? VD_DEFENDER_SPECS[activeTool].cost : 1;

    const nearestEnemyRowByLane = {};
    for (let l = 0; l < gridLanes; l += 1) {
      const laneEnemies = enemies.filter((e) => Number(e.lane) === l);
      nearestEnemyRowByLane[l] = laneEnemies.length
        ? Math.min(...laneEnemies.map((e) => Number(e.row)))
        : null;
    }

    const queuedStrikePreview = (!isPlayback && queue.some((a) => a.type === "strike"))
      ? vdEstimateTurnPreview(examLike, queue, null)
      : null;
    const queuedStrikeTargetIds = queuedStrikePreview ? queuedStrikePreview.queuedStrikeTargetIds : new Set();
    const queuedStrikeCellKeys = new Set(
      queuedStrikePreview ? queuedStrikePreview.queuedStrikeCells.map((c) => `${c.lane}:${c.row}`) : []
    );

    const sentinelSightMap = {};
    const sentinelTargetIds = new Set();
    const railgunTargetIds = new Set();
    const markSight = (l, r, flags, isGhost, isPierce) => {
      const key = `${l}:${r}`;
      if (!sentinelSightMap[key]) {
        sentinelSightMap[key] = { origin: false, pass: false, target: false, same: false, hasLive: false, hasGhost: false, pierce: false };
      }
      const entry = sentinelSightMap[key];
      if (flags.origin) entry.origin = true;
      if (flags.pass) entry.pass = true;
      if (flags.target) entry.target = true;
      if (flags.same) entry.same = true;
      if (isPierce) entry.pierce = true;
      if (isGhost) entry.hasGhost = true;
      else entry.hasLive = true;
    };
    const allShooters = [
      ...defenders.filter((d) => d.kind === "sentinel" || d.kind === "aegis" || d.kind === "railgun")
        .map((d) => ({ kind: d.kind, lane: Number(d.lane), row: Number(d.row), isGhost: false })),
      ...queue.filter((a) => a.type === "deploy" && (a.unit === "sentinel" || a.unit === "aegis" || a.unit === "railgun"))
        .map((a) => ({ kind: a.unit, lane: Number(a.lane), row: Number(a.row), isGhost: true })),
    ];
    allShooters.forEach((sn) => {
      const isPierce = sn.kind === "railgun";
      const candidates = enemies.filter((e) => Number(e.lane) === sn.lane && Number(e.row) >= sn.row);
      if (isPierce) {
        const endRow = gridRows - 1;
        const enemyRowSet = new Set(candidates.map((e) => Number(e.row)));
        if (!sn.isGhost) {
          candidates.forEach((e) => { if (e.id) railgunTargetIds.add(e.id); });
        }
        for (let r = sn.row; r <= endRow; r += 1) {
          const isTargetHere = enemyRowSet.has(r);
          if (r === sn.row) {
            markSight(sn.lane, r, { origin: r < endRow, same: isTargetHere }, sn.isGhost, true);
          } else {
            markSight(sn.lane, r, { pass: r < endRow, target: isTargetHere }, sn.isGhost, true);
          }
        }
        return;
      }
      if (!candidates.length) return;
      const tRow = Math.min(...candidates.map((e) => Number(e.row)));
      if (!sn.isGhost) {
        candidates.forEach((e) => {
          if (Number(e.row) === tRow && e.id) sentinelTargetIds.add(e.id);
        });
      }
      if (sn.row === tRow) {
        markSight(sn.lane, sn.row, { same: true }, sn.isGhost, false);
        return;
      }
      for (let r = sn.row; r <= tRow; r += 1) {
        if (r === sn.row) markSight(sn.lane, r, { origin: true }, sn.isGhost, false);
        else if (r === tRow) markSight(sn.lane, r, { target: true }, sn.isGhost, false);
        else markSight(sn.lane, r, { pass: true }, sn.isGhost, false);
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
          const isJug = e.kind === "juggernaut";
          const isHeavy = e.kind === "breaker";
          const eMax = vdEnemyMaxHp(e.kind, stageNum, e.hp);
          const eHp = Number(e.hp || 0);
          const ePct = Math.max(0, Math.min(100, Math.round((eHp / Math.max(1, eMax)) * 100)));
          const eKind = isJug ? "juggernaut" : (isHeavy ? "breaker" : "intruder");
          const eName = isJug ? "Juggernaut" : (isHeavy ? "Breaker" : "Intruder");
          const eCardCls = isJug ? "vd-enemy-juggernaut" : (isHeavy ? "vd-enemy-heavy" : "vd-enemy");
          const isRailTargeted = !isPlayback && e.id && railgunTargetIds.has(e.id);
          const isTargeted = !isPlayback && e.id && sentinelTargetIds.has(e.id);
          const isQueuedStrike = !isPlayback && e.id && queuedStrikeTargetIds.has(e.id);
          const lockHtml = isRailTargeted
            ? `<span class="vd-lock-ring is-pierce" aria-hidden="true"></span>`
            : (isTargeted ? `<span class="vd-lock-ring" aria-hidden="true"></span>` : "");
          const queuedStrikeTag = isQueuedStrike
            ? `<span class="vd-queued-strike-tag" aria-label="Target Strike antrean">TARGET</span>`
            : "";
          const isNearVault = !isPlayback && r <= 1;
          const isVaultRow = !isPlayback && r === 0;
          const isLowHp = eHp > 0 && eHp / Math.max(1, eMax) <= 0.5;
          const ambientCls = isPlayback ? "" : (isJug ? " vd-ambient-juggernaut" : (isHeavy ? " vd-ambient-breaker" : " vd-ambient-intruder"));
          const statusCls = `${isNearVault ? " is-near-vault" : ""}${isVaultRow ? " is-vault-row" : ""}${isLowHp ? " is-low-hp" : ""}${isQueuedStrike ? " vd-queued-strike-target" : ""}`;
          const idleDelay = `style="animation-delay:${((l * 0.27 + r * 0.19 + eIdx * 0.13) % 1.4).toFixed(2)}s;"`;
          const isAdv = Boolean(turnFx && turnFx.advancingEnemyIds.has(e.id));
          const stepDelta = isAdv && turnFx.enemyStepRows ? Number(turnFx.enemyStepRows[e.id] || 1) : 1;
          const stepY = Math.round(vdComputeEnemyMoveOffset(stepDelta, 0, opts.cellPitch || 78, 0));
          const cardStyle = isAdv ? ` style="--vd-step-y:${stepY}px;"` : "";
          const eFxCls = turnFx
            ? `${turnFx.hitEnemyIds.has(e.id) ? " vd-fx-hit vd-fx-hitstop" : ""}`
              + `${turnFx.spawnedEnemyIds.has(e.id) ? " vd-fx-spawn" : ""}`
              + `${isAdv ? " vd-fx-advance" : ""}`
              + `${turnFx.lungingEnemyIds.has(e.id) ? " vd-fx-lunge" : ""}`
            : "";
          return `
            <div class="vd-unit-card ${eCardCls}${ambientCls}${statusCls}${eFxCls}"${cardStyle} title="${esc(eName)} · HP ${esc(e.hp)}/${esc(eMax)} · DMG ${esc(e.dmg)}">
              ${queuedStrikeTag}
              ${isJug ? `<span class="vd-boss-warn" aria-label="Musuh Berat Juggernaut">&#9888; JUG</span>` : ""}
              <div class="vd-sprite-wrap" ${isPlayback ? "" : idleDelay}><span class="vd-contact-shadow" aria-hidden="true"></span>${vdSpriteSvg(eKind)}${lockHtml}</div>
              <div class="vd-unit-foot">
                <div class="vd-hp-bar"><div class="vd-hp-fill" style="width:${ePct}%;"></div></div>
                <div class="vd-unit-meta"><span class="vd-unit-hp-txt">${esc(e.hp)}/${esc(eMax)}</span><span class="vd-role-pill">D${esc(e.dmg)}</span></div>
              </div>
            </div>`;
        }).join("");

        const dHtml = dHere.map((d) => {
          const dKind = vdIsDeployUnit(d.kind) ? d.kind : "sentinel";
          const dSpec = VD_DEFENDER_SPECS[dKind];
          const dMax = vdDefenderMaxHp(dKind, d.hp);
          const dHp = Number(d.hp || 0);
          const dPct = Math.max(0, Math.min(100, Math.round((dHp / Math.max(1, dMax)) * 100)));
          const isLowHp = dHp > 0 && dHp / Math.max(1, dMax) <= 0.5;
          const dAmbientCls = isPlayback ? "" : ` vd-ambient-${dKind}`;
          const dIdleDelay = isPlayback ? "" : ` style="animation-delay:${((l * 0.21 + r * 0.17) % 1.2).toFixed(2)}s;"`;
          const dFxCls = turnFx
            ? `${turnFx.deployedDefenderIds.has(d.id) ? " vd-fx-deploy" : ""}`
              + `${turnFx.hitDefenderIds.has(d.id) ? " vd-fx-hit vd-fx-hitstop" : ""}`
              + `${turnFx.recoilDefenderIds.has(d.id) ? " vd-fx-recoil" : ""}`
            : "";
          return `
            <div class="vd-unit-card ${dSpec.cardCls}${dAmbientCls}${isLowHp ? " is-low-hp" : ""}${dFxCls}" title="${esc(dSpec.label)} · HP ${esc(d.hp)}/${esc(dMax)}${dSpec.piercing ? " · Piercing" : ""}">
              <div class="vd-sprite-wrap"${dIdleDelay}><span class="vd-contact-shadow" aria-hidden="true"></span>${vdSpriteSvg(dKind)}</div>
              <div class="vd-unit-foot">
                <div class="vd-hp-bar"><div class="vd-hp-fill" style="width:${dPct}%;"></div></div>
                <div class="vd-unit-meta"><span class="vd-unit-hp-txt">${esc(d.hp)}/${esc(dMax)}</span><span class="vd-role-pill">${esc(dSpec.role)}</span></div>
              </div>
            </div>`;
        }).join("");

        const qPreview = qHere.map((a) => {
          const qKind = vdIsDeployUnit(a.unit) ? a.unit : "sentinel";
          const qName = VD_DEFENDER_SPECS[qKind].label;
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
            if (canFreezeAct && remAp >= activeDeployCost) {
              const tLabel = VD_DEFENDER_SPECS[activeTool].label;
              cellAct = "deploy";
              cellStateCls = `vd-cell-interactive vd-cell-act-deploy${deployToolActive ? " vd-cell-deploy-valid" : ""}`;
              cellTitle = `Klik untuk Deploy ${tLabel} di J${l}·B${r} (${activeDeployCost} AP)`;
            } else {
              cellStateCls = "vd-cell-disabled";
              cellTitle = !canFreezeAct ? "Layanan dibekukan sementara." : `AP tidak cukup (butuh ${activeDeployCost} AP, tersisa ${remAp} AP).`;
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
          if (sightEntry.pierce) sClasses.push("vd-sight-pierce");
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
          } else if (turnFx.railgunLanes && turnFx.railgunLanes.has(l)) {
            fxBeamHtml = `<span class="vd-fx-beam is-railgun" aria-hidden="true"></span>`;
          } else if (turnFx.sentinelLanes.has(l)) {
            fxBeamHtml = `<span class="vd-fx-beam is-sentinel" aria-hidden="true"></span>`;
          } else if (turnFx.aegisLanes && turnFx.aegisLanes.has(l)) {
            fxBeamHtml = `<span class="vd-fx-beam is-aegis" aria-hidden="true"></span>`;
          }
          const sparkKind = turnFx.cellSparks && turnFx.cellSparks[`${l}:${r}`];
          if (sparkKind) fxSparkHtml = vdSparksHtml(sparkKind);
          const floats = (turnFx.cellFloats && turnFx.cellFloats[`${l}:${r}`]) || [];
          fxFloatHtml = floats.map((f, fIdx) =>
            `<span class="vd-fx-float is-${esc(f.kind)}" style="top:${16 + fIdx * 18}%;" aria-hidden="true">${esc(f.text)}</span>`
          ).join("");
        }
        const queuedCellCls = queuedStrikeCellKeys.has(`${l}:${r}`) ? " vd-cell-queued-strike" : "";
        cells.push(`
          <div class="vd-cell ${rowCls} ${cellStateCls}${queuedCellCls}" data-vd-cell-lane="${l}" data-vd-cell-row="${r}" ${hoverStrikeAttr} ${interAttrs} title="${esc(cellTitle)}">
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

    const conduits = Array.from({ length: gridLanes }, () =>
      `<span class="vd-conduit-rail" aria-hidden="true"><span class="vd-conduit-line"></span></span>`
    ).join("");
    const segCount = Math.max(1, maxVaultHp);
    const shieldSegments = Array.from({ length: segCount }, (_, idx) =>
      `<span class="vd-vseg${idx < vaultHp ? " is-on" : ""}" aria-hidden="true"></span>`
    ).join("");
    const modeSpec = VD_DEFENDER_SPECS[activeTool];
    const modeCls = modeSpec ? modeSpec.modeCls : "is-strike";
    const modeText = modeSpec ? modeSpec.modeText : "Mode: Strike";
    const bannerText = phaseLabel || (turnFx && turnFx.banner) || "";
    const bannerTone = opts.phaseTone || (turnFx && turnFx.bannerTone) || "";
    const stageClearText = (turnFx && turnFx.stageClearText) || "";
    const cinemaBanner = opts.cinemaBanner || null;
    const vaultFullCls = vaultHp >= maxVaultHp ? " is-full" : "";

    return `
      ${vdCornerOrnamentsHtml()}
      <div class="vd-scanline" aria-hidden="true"></div>
      ${bannerText ? `<div class="vd-phase-banner ${esc(bannerTone)}" id="vd-phase-pill">${esc(bannerText)}</div>` : ""}
      ${cinemaBanner ? `<div class="vd-cinema-banner ${esc(cinemaBanner.tone || "is-royal")}" role="status"><div class="vd-cinema-title">${esc(cinemaBanner.title)}</div><div class="vd-cinema-sub">${esc(cinemaBanner.sub)}</div></div>` : ""}
      ${stageClearText ? `<div class="vd-stage-clear-banner" role="status"><div class="vd-stage-clear-title">STAGE BERSIH</div><div class="vd-stage-clear-sub">${esc(stageClearText)}</div></div>` : ""}
      <div class="vd-flow-bar">
        <div class="vd-flow-left">
          <span class="vd-flow-pill spawn">&#9660; Spawn (B3)</span>
          <span class="vd-flow-pill vault">&#9632; Brankas (B0)</span>
          <span class="vd-mode-pill ${modeCls}">${esc(modeText)}</span>
        </div>
        <div class="vd-flow-right">
          <div class="vd-view-toggle" role="group" aria-label="Tampilan arena 2D / 3D">
            <button type="button" class="vd-sfx-btn" data-vd-view="2d" aria-pressed="${!vd3dCtrl}">2D</button>
            <button type="button" class="vd-sfx-btn" data-vd-view="3d" aria-pressed="${Boolean(vd3dCtrl)}">3D</button>
          </div>
          <button type="button" class="vd-sfx-btn ${vdSoundEnabled ? "is-on" : ""}" id="btn-vd-sfx" aria-pressed="${vdSoundEnabled ? "true" : "false"}" title="Aktifkan/matikan efek suara Web Audio">${vdSoundEnabled ? "&#128266; SFX ON" : "&#128263; SFX OFF"}</button>
        </div>
      </div>
      <div class="vd-lane-head">${laneHeaders}</div>
      <div class="vd-grid">${cells.join("")}</div>
      <div class="vd-conduit-bridge" aria-hidden="true">${conduits}</div>
      <div class="vd-vault-wall ${vaultBarCls}${vaultFullCls}${turnFx && turnFx.vaultFx ? ` ${turnFx.vaultFx}` : ""}">
        ${turnFx && turnFx.vaultSparks ? vdSparksHtml(turnFx.vaultSparks) : ""}
        ${turnFx && turnFx.vaultFloat ? `<span class="vd-fx-float is-${esc(turnFx.vaultFloat.kind)}" aria-hidden="true">${esc(turnFx.vaultFloat.text)}</span>` : ""}
        <div class="vd-vault-wall-left">
          ${vdVaultDoorSvg(vaultBarCls)}
          <div class="vd-vault-meta">
            <span class="vd-vault-title">${vdVaultCrownSvg()}<span>Inti Brankas</span></span>
            <span class="vd-vault-sub">Pertahankan Baris 0 (HP &gt; 0)</span>
          </div>
        </div>
        <div class="vd-vault-hp-box">
          <span class="vd-vault-hp-val">HP ${esc(vaultHp)} / ${esc(maxVaultHp)}</span>
          <div class="vd-vault-segments" role="img" aria-label="Perisai Brankas ${esc(vaultHp)} dari ${esc(maxVaultHp)}">${shieldSegments}</div>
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
    const quizClock = el.closest(".aq-clock");
    const timeBar = quizClock?.querySelector(".aq-time-bar");
    const tick = () => {
      const remainSec = Math.max(0, Math.ceil((deadlineMs - Date.now()) / 1000));
      const mm = String(Math.floor(remainSec / 60)).padStart(2, "0");
      const ss = String(remainSec % 60).padStart(2, "0");
      if (quizClock) {
        el.textContent = `${mm}:${ss}`;
        quizClock.dataset.time = remainSec <= 15 ? "critical" : (remainSec <= 30 ? "warning" : "normal");
        timeBar.value = remainSec;
      } else {
        el.textContent = `Sisa waktu: ${mm}:${ss}`;
        el.classList.toggle("urgent", remainSec <= 15);
      }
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

  const renderAdvancedQuiz = (cur) => {
    const questions = cur.questions || [];
    const chips = questions.map((_, idx) => `
      <button type="button" class="aq-chip" data-aq-index="${idx}" aria-controls="aq-question-${idx}"
        aria-label="Soal ${idx + 1}, belum dijawab">
        ${idx + 1}<span class="aq-chip-mark" aria-hidden="true">&middot;</span>
      </button>`).join("");
    const cards = questions.map((q, idx) => `
      <section class="aq-question" id="aq-question-${idx}" role="group" aria-labelledby="aq-title-${idx}">
        <h4 tabindex="-1" id="aq-title-${idx}" aria-describedby="aq-prompt-${idx}">Soal ${idx + 1}</h4>
        <p class="aq-prompt" id="aq-prompt-${idx}">${esc(q.prompt)}</p>
        <div class="aq-options">
          ${(q.options || []).map((option) => `
            <label class="aq-option">
              <input type="radio" name="q_${esc(q.id)}" value="${esc(option.key)}" required />
              <span><strong>${esc(option.key)}.</strong> ${esc(option.label)}</span>
            </label>`).join("")}
        </div>
      </section>`).join("");
    return `<form id="promo-quiz-form" class="aq-form" novalidate>
      <section class="aq-header" aria-labelledby="aq-heading">
        <h3 id="aq-heading">${modeLabel(cur.mode)}</h3>
        <div class="aq-hud">
          ${cur.deadline_at_wib ? `<div class="aq-stat aq-clock">
            <span class="aq-stat-label" id="aq-clock-label">Sisa waktu</span>
            <strong id="promo-timer" role="timer" aria-labelledby="aq-clock-label">--:--</strong>
            <progress class="aq-time-bar" max="${Number(cur.time_limit_seconds) || 1}" value="0" aria-hidden="true"></progress>
          </div>` : ""}
          <div class="aq-stat">
            <span class="aq-stat-label">Ambang lulus</span>
            <strong>${esc(cur.pass_min)} / ${esc(cur.total_questions)} benar</strong>
          </div>
        </div>
        <div class="aq-progress">
          <output class="aq-count">0 / ${questions.length} terjawab</output>
          <div class="aq-chips" role="group" aria-label="Navigasi soal">${chips}</div>
        </div>
        <p class="aq-feedback" role="status"></p>
      </section>
      <div class="aq-questions">${cards}</div>
      <button type="submit" class="btn aq-submit">Kirim Jawaban Ujian</button>
    </form>`;
  };

  const bindAdvancedQuiz = (form, cur) => {
    const questions = [...form.querySelectorAll(".aq-question")];
    const chips = [...form.querySelectorAll(".aq-chip")];
    const counter = form.querySelector(".aq-count");
    const feedback = form.querySelector(".aq-feedback");
    const submit = form.querySelector(".aq-submit");
    let flagMissing = false;

    const focusQuestion = (question) => {
      const heading = question.querySelector("h4");
      heading.focus({ preventScroll: true });
      question.scrollIntoView({
        behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
        block: "start",
      });
    };
    const updateProgress = () => {
      const missing = [];
      questions.forEach((question, idx) => {
        const answered = Boolean(question.querySelector(":checked"));
        if (!answered) missing.push(question);
        const markMissing = flagMissing && !answered;
        const chip = chips[idx];
        chip.dataset.answered = answered;
        chip.dataset.missing = markMissing;
        chip.setAttribute("aria-label", `Soal ${idx + 1}, ${answered ? "terjawab" : "belum dijawab"}`);
        chip.querySelector(".aq-chip-mark").textContent = answered ? "✓" : "·";
        question.dataset.missing = markMissing;
      });
      const ready = questions.length > 0 && missing.length === 0;
      const summary = `${questions.length - missing.length} / ${questions.length} terjawab`;
      if (counter.textContent !== summary) counter.textContent = summary;
      form.dataset.ready = ready;
      form.dataset.incomplete = flagMissing && !ready;
      const message = flagMissing && !ready ? "Lengkapi soal yang disorot." : "";
      if (feedback.textContent !== message) feedback.textContent = message;
      return missing;
    };

    form.querySelector(".aq-chips").addEventListener("click", (event) => {
      const chip = event.target.closest(".aq-chip");
      if (chip) focusQuestion(questions[Number(chip.dataset.aqIndex)]);
    });
    form.addEventListener("change", updateProgress);
    updateProgress();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      const nonce = cur.nonce;
      if (typeof nonce !== "string" || !nonce) {
        showToast("Sesi ujian tidak valid. Muat ulang halaman.", "warn");
        return;
      }
      const answers = collectAnswers(form, cur.questions || []);
      if (!answers) {
        flagMissing = true;
        const [firstMissing] = updateProgress();
        if (firstMissing) focusQuestion(firstMissing);
        return;
      }
      submit.disabled = true;
      try {
        const data = await api("/work/office/api/promotion/exam/quiz/submit", "POST", { answers, nonce });
        showToast(data.message || "Jawaban ujian terkirim.", data.result && data.result.passed ? "ok" : "warn");
        render(data.state);
      } catch (err) {
        showToast(err.message, "bad");
        if (err.state) render(err.state);
      } finally {
        submit.disabled = false;
      }
    });
  };

  const renderRapidExam = (cur, canAct) => {
    const moving = cur.subvariant === "moving_target";
    const cols = Number((moving ? cur.grid_size : cur.grid_cols) || 4);
    const nextNum = Number(cur.step_index) + 1;
    const title = moving ? "Target Bergerak" : "Urutan Angka";
    const guide = moving
      ? "Klik TARGET setiap kali berpindah. Hindari Anomali."
      : `Ketuk angka berurutan dari 1 hingga ${esc(cur.total_steps)}.`;
    const cellsHtml = moving
      ? (cur.cells || []).map((cell) => {
        const empty = cell.label === "KOSONG";
        const cls = cell.label === "TARGET" ? "rv-target" : (empty ? "rv-empty" : "rv-anomaly");
        const label = empty ? ' aria-label="Ubin kosong"' : "";
        return `<button type="button" class="rv-cell ${cls}" data-rv-row="${esc(cell.row)}" data-rv-col="${esc(cell.col)}"${label} ${canAct ? "" : "disabled"}>${empty ? "&middot;" : esc(cell.label)}</button>`;
      }).join("")
      : (cur.numbers || []).map((num, idx) => {
        const done = num < nextNum;
        const check = done ? '<span class="rv-check" aria-hidden="true">&#10003;</span>' : "";
        const label = done ? ` aria-label="${esc(num)}, selesai"` : "";
        return `<button type="button" class="rv-cell ${done ? "rv-done" : ""}" data-rv-idx="${idx}"${label} ${done || !canAct ? "disabled" : ""}>${esc(num)}${check}</button>`;
      }).join("");
    const progressLabel = moving ? "Langkah" : "Selesai";
    const progress = `<div class="rv-stat">
      <span class="rv-stat-label">${progressLabel}</span>
      <strong>${esc(cur.step_index)} / ${esc(cur.total_steps)}</strong>
      <progress class="rv-progress" aria-label="${progressLabel}" value="${esc(cur.step_index)}" max="${esc(cur.total_steps)}"></progress>
    </div>`;
    return `<section class="rv-panel" tabindex="-1" aria-label="${title}">
      <div class="rv-heading">
        <h3>${title}</h3>
        ${cur.deadline_at_wib ? '<span class="timer-pill" id="promo-timer">Sisa waktu: 00:00</span>' : ""}
      </div>
      <p class="rv-guide">${guide}</p>
      <div class="rv-hud">
        ${moving ? `${progress}<div class="rv-stat rv-stat-errors">
          <span class="rv-stat-label">Kesalahan</span>
          <strong>${esc(cur.misses)} / ${esc(cur.max_misses)}</strong>
        </div>` : `<div class="rv-stat rv-stat-next">
          <span class="rv-stat-label">Next</span><strong>${esc(nextNum)}</strong>
        </div>${progress}`}
      </div>
      <div class="rv-feedback" role="status"></div>
      <div class="rv-grid${moving ? " rv-grid-moving" : ""}" role="group" aria-label="Papan ${title}"
        style="grid-template-columns:repeat(${cols}, minmax(0, 1fr));">${cellsHtml}</div>
    </section>`;
  };

  const bindRapidExam = (cur) => {
    const panel = rootEl.querySelector(".rv-panel");
    if (!panel) return;
    const grid = panel.querySelector(".rv-grid");
    const moving = cur.subvariant === "moving_target";

    const showFeedback = (board, cell, kind, message, nextTarget = null) => {
      clearTimeout(rapidFeedbackTimer);
      const slot = board.querySelector(".rv-feedback");
      slot.dataset.kind = kind;
      slot.textContent = message;
      slot.removeAttribute("title");
      const effect = kind === "hit" ? "is-hit" : "is-miss";
      cell?.classList.remove("is-hit", "is-miss");
      cell?.classList.add(effect);
      nextTarget?.classList.add("is-next");
      rapidFeedbackTimer = setTimeout(() => {
        cell?.classList.remove(effect);
        nextTarget?.classList.remove("is-next");
      }, 380);
    };

    grid.addEventListener("click", async (event) => {
      const btn = event.target.closest(".rv-cell");
      if (!btn || btn.disabled || rapidInFlight) return;
      rapidInFlight = true;
      grid.setAttribute("aria-busy", "true");
      grid.querySelectorAll(".is-hit, .is-miss, .is-next").forEach((cell) => {
        cell.classList.remove("is-hit", "is-miss", "is-next");
      });

      const position = moving
        ? { row: Number(btn.dataset.rvRow), col: Number(btn.dataset.rvCol) }
        : { cell_index: Number(btn.dataset.rvIdx) };
      const cellSelector = moving
        ? `[data-rv-row="${position.row}"][data-rv-col="${position.col}"]`
        : `[data-rv-idx="${position.cell_index}"]`;
      const anomaly = btn.classList.contains("rv-anomaly");
      const matchesBoard = moving
        ? btn.classList.contains("rv-target")
        : Number(cur.numbers[position.cell_index]) === Number(cur.step_index) + 1;
      showFeedback(panel, btn, matchesBoard ? "hit" : "miss", "Memeriksa pilihan…");

      try {
        const data = await api("/work/office/api/promotion/exam/rapid/action", "POST", {
          step_index: cur.step_index,
          nonce: cur.nonce,
          ...position,
        });
        if (!panel.isConnected) return;
        const result = data.result;
        const kind = result.hit ? "hit" : "miss";
        const message = result.timed_out ? "Waktu habis."
          : result.hit ? (moving ? "Tepat! Target berpindah." : "Tepat! Lanjut ke angka berikutnya.")
          : anomaly ? "Anomali terpicu."
          : moving ? "Meleset! Cari ubin TARGET." : "Urutan salah.";
        const restoreFocus = grid.contains(document.activeElement);
        if (result.exam_finished) {
          showFeedback(panel, btn, kind, result.hit ? "Ujian selesai!" : message);
          const feedbackHold = vdPrefersReducedMotion() ? 180 : 280;
          await new Promise((resolve) => setTimeout(resolve, feedbackHold));
          if (!panel.isConnected) return;
          showToast(data.message || message, result.exam_passed ? "ok" : "warn");
          render(data.state);
          return;
        }

        render(data.state);
        const nextPanel = rootEl.querySelector(".rv-panel");
        if (!nextPanel) return;
        const clicked = nextPanel.querySelector(cellSelector);
        const nextTarget = moving && result.hit ? nextPanel.querySelector(".rv-target") : null;
        showFeedback(nextPanel, clicked, kind, message, nextTarget);
        if (restoreFocus) {
          // Keep keyboard focus without revealing the next number's tile.
          const focus = nextTarget || (clicked && !clicked.disabled ? clicked : nextPanel);
          (focus.disabled ? nextPanel : focus).focus({ preventScroll: true });
        }
      } catch (err) {
        if (!panel.isConnected) return;
        if (err.state) render(err.state);
        const nextPanel = rootEl.querySelector(".rv-panel");
        if (nextPanel) {
          showFeedback(nextPanel, nextPanel.querySelector(cellSelector), "miss", "Aksi gagal. Coba lagi.");
          nextPanel.querySelector(".rv-feedback").title = err.message;
        } else {
          showToast(err.message, "bad");
        }
      } finally {
        grid.removeAttribute("aria-busy");
        rapidInFlight = false;
      }
    });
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
    const rapid = pStatus === "EXAM_IN_PROGRESS" && cur && !pExam.awaiting_next_exam
      && cur.mode === "rapid_validation"
      && (cur.subvariant === "moving_target" || cur.subvariant === "number_sequence");
    const advancedQuiz = pStatus === "EXAM_IN_PROGRESS" && cur && !pExam.awaiting_next_exam
      && cur.mode === "advanced_quiz";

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
            <div class="brand-sub">Progres ujian: <strong>${esc(doneCount)} / ${esc(pExam.required_exams)}</strong> selesai${cur && !rapid && !advancedQuiz ? ` &bull; Mode: <strong>${esc(modeLabel(cur.mode, cur.subvariant))}</strong>` : ""}</div>
            ${cur && cur.deadline_at_wib && !rapid && !advancedQuiz ? `<span class="timer-pill" id="promo-timer">Sisa waktu: --:--</span>` : ""}
          </div>`;

        if (pExam.awaiting_next_exam || !cur) {
          body = progGrid + headerMeta + `
            <div class="notice notice-ok">Ujian tahap sebelumnya lulus! Lanjutkan ke ujian mode berikutnya.</div>
            <button type="button" class="btn btn-primary" id="btn-promo-start" ${s.freeze_open ? "" : "disabled"}>Mulai Ujian Berikutnya</button>`;
        } else if (advancedQuiz) {
          body = progGrid + headerMeta + renderAdvancedQuiz(cur);
        } else if (cur.mode === "vault_defense") {
          const nextVdKey = `${cur.exam_id || ""}:${cur.step_index ?? 0}`;
          if (nextVdKey !== vdStateKey) {
            vdStateKey = nextVdKey;
            vdQueue = [];
          }
          const turnFx = (vdPendingFx && vdPendingFx.key === nextVdKey) ? vdPendingFx : null;
          if (turnFx) {
            vdPendingFx = null;
            vdPendingCanvasEvents = (turnFx.fxEvents && turnFx.fxEvents.length) ? turnFx.fxEvents.slice() : null;
          } else {
            vdPendingCanvasEvents = null;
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
          const selLane = Math.max(0, Math.min(gridLanes - 1, Number(vdDeployLane || 0)));
          const selRow = Math.max(0, Math.min(gridRows - 2, Number(vdDeployRow || 0)));
          const selUnit = vdIsDeployUnit(vdDeployUnit) ? vdDeployUnit : "sentinel";
          const selUnitSpec = VD_DEFENDER_SPECS[selUnit];
          const selDeployCost = selUnitSpec.cost;
          const activeTool = vdIsDeployUnit(vdActiveTool) ? vdActiveTool : "strike";
          const curStepIndex = Number(cur.step_index ?? 0);
          const prevHud = vdLastHudSnap;
          const hudMotionOk = !vdPrefersReducedMotion();
          const sameExamStage = Boolean(prevHud && prevHud.examId === (cur.exam_id || "") && prevHud.stage === stageNum);
          const hpDropCls = (hudMotionOk && sameExamStage && vaultHp < prevHud.vaultHp) ? " is-hp-drop" : "";
          const hpHealCls = (hudMotionOk && sameExamStage && vaultHp > prevHud.vaultHp) ? " is-hp-heal" : "";
          const apPopCls = (hudMotionOk && sameExamStage && remAp !== prevHud.remAp && (prevHud.stepIndex === curStepIndex || vdQueue.length > 0)) ? " is-ap-pop" : "";
          const logFresh = Boolean(hudMotionOk && sameExamStage && curStepIndex > prevHud.stepIndex);
          vdLastHudSnap = { examId: cur.exam_id || "", stage: stageNum, stepIndex: curStepIndex, vaultHp, remAp };

          let cinemaBanner = null;
          if (!vdPrefersReducedMotion()) {
            const hasJug = enemies.some((e) => e.kind === "juggernaut");
            const isFinalWave = Number(cur.remaining_waves_in_stage) === 0 && enemies.length > 0;
            const stageIntroKey = `${cur.exam_id || ""}:S${stageNum}:intro`;
            const jugKey = `${cur.exam_id || ""}:S${stageNum}:jug`;
            const finalKey = `${cur.exam_id || ""}:S${stageNum}:final`;
            if ((Number(cur.step_index || 0) === 0 || (turnFx && turnFx.stageChanged)) && !vdSeenCinemaKeys.has(stageIntroKey)) {
              vdSeenCinemaKeys.add(stageIntroKey);
              cinemaBanner = { title: `STAGE ${stageNum} / ${totalStages}`, sub: "PERTAHANKAN BRANKAS", tone: "is-royal" };
            } else if (hasJug && !vdSeenCinemaKeys.has(jugKey)) {
              vdSeenCinemaKeys.add(jugKey);
              cinemaBanner = { title: "ANCAMAN BERAT", sub: "JUGGERNAUT MEMASUKI ARENA", tone: "is-boss" };
            } else if (isFinalWave && !vdSeenCinemaKeys.has(finalKey)) {
              vdSeenCinemaKeys.add(finalKey);
              cinemaBanner = { title: "GELOMBANG PUNCAK", sub: `STAGE ${stageNum} / ${totalStages} · GELOMBANG TERAKHIR`, tone: "is-boss" };
            }
          }

          const boardInnerHtml = vdBuildBoardHtml(cur, {
            queue: vdQueue,
            activeTool,
            remAp,
            canFreezeAct,
            turnFx,
            phaseLabel: "",
            isPlayback: false,
            cinemaBanner,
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
          } else if (remAp < selDeployCost) {
            deployBlocked = true;
            deployReason = `Butuh ${selDeployCost} AP (tersisa ${remAp} AP).`;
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
            const unitDesc = selUnit === "barrier"
              ? "Barrier (1 AP · 5 HP · Blokir)"
              : (selUnit === "aegis"
                ? "Aegis (1 AP · 4 HP · Blokir + DMG 1)"
                : (selUnit === "railgun"
                  ? "Railgun (2 AP · 2 HP · DMG 2 Piercing)"
                  : "Sentinel (1 AP · 2 HP · DMG 2)"));
            deployReason = `Siap pasang ${unitDesc} di J${selLane}·B${selRow}.`;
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
                  : (a.type === "deploy" ? `${(VD_DEFENDER_SPECS[a.unit] && VD_DEFENDER_SPECS[a.unit].label) || "Sentinel"} J${a.lane}·B${a.row}`
                    : (a.type === "repair" ? "Repair +3 HP" : "Pass"));
                return `<button type="button" class="vd-q-chip" data-vd-rm="${idx}" title="Hapus dari antrean"><span class="vd-q-num">${idx + 1}</span><span>${esc(txt)}</span><span aria-hidden="true">&times;</span></button>`;
              }).join("")
            : `<span class="vd-tool-hint">Antrean kosong = Pass</span>`;

          const toolHint = !canFreezeAct
            ? "Layanan sedang dibekukan sementara."
            : (remAp < 1
              ? "AP habis — klik Eksekusi Giliran atau hapus chip antrean."
              : (VD_DEFENDER_SPECS[activeTool]
                ? VD_DEFENDER_SPECS[activeTool].hintText
                : "Alat Strike aktif: klik gerbang atau koridor musuh untuk antre serangan (3 DMG)."));

          const logFreshCls = logFresh ? " is-fresh" : "";
          const logItems = (cur.last_turn_log || []).map((line, lIdx) => {
            const meta = vdLogMeta(line);
            const delayAttr = logFresh ? ` style="animation-delay:${Math.min(240, lIdx * 42)}ms;"` : "";
            return `<li class="vd-log-item ${meta.cls}${logFreshCls}"${delayAttr}><span class="vd-log-tag">${esc(meta.tag)}</span><span>${esc(line)}</span></li>`;
          }).join("");

          const initialPreview = vdEstimateTurnPreview(cur, vdQueue, null);
          const submitLabel = vdQueue.length ? `Eksekusi Giliran (${usedAp} AP)` : "Eksekusi Giliran (Pass)";

          body = headerMeta + `<div class="vd-arena-shell">
            <div class="vd-kpi-grid">
              <div class="kpi">
                <div class="kpi-lbl">Stage / Giliran</div>
                <div class="kpi-val">${esc(stageNum)}/${esc(totalStages)} &bull; T${esc(turnNum)}/${esc(maxTurns)}</div>
              </div>
              <div class="kpi vd-kpi-hp${hpDropCls}${hpHealCls}">
                <div class="kpi-lbl">HP Brankas</div>
                <div class="kpi-val">${esc(vaultHp)} / ${esc(maxVaultHp)}</div>
                <div class="vd-vault-bar"><div class="vd-vault-bar-fill ${vaultBarCls}" style="width:${vaultPct}%;"></div></div>
              </div>
              <div class="kpi">
                <div class="kpi-lbl">Gelombang Sisa</div>
                <div class="kpi-val">${esc(cur.remaining_waves_in_stage)} / 3</div>
              </div>
              <div class="kpi vd-kpi-ap${apPopCls}">
                <div class="kpi-lbl">AP Tersisa</div>
                <div class="kpi-val">${esc(remAp)} / ${esc(maxAp)} AP</div>
              </div>
            </div>

            <details class="vd-guide" id="vd-guide"${vdGuideOpen ? " open" : ""}>
              <summary>Cara Main Vault Defense (Aturan Asli)</summary>
              <div class="vd-guide-grid">
                <div class="vd-guide-item"><strong>Tujuan Menang:</strong> Bertahan hingga semua gelombang di <strong>${esc(totalStages)} stage</strong> habis (batas waktu <strong>${esc(cur.time_limit_seconds || 300)}s</strong>, maks ${esc(maxTurns)} giliran/stage) dengan HP Brankas &gt; 0.</div>
                <div class="vd-guide-item"><strong>AP &amp; Giliran:</strong> Setiap giliran mendapat <strong>${esc(maxAp)} AP</strong> (tidak bisa ditabung). Antrean kosong berarti <strong>Pass</strong>.</div>
                <div class="vd-guide-item"><strong>Musuh:</strong> <em>Intruder</em> (DMG 1, HP ${esc(2 + Math.floor(stageNum / 2))} di Stage ${esc(stageNum)}), <em>Breaker</em> (DMG 2, HP ${esc(4 + Math.floor(stageNum / 2))}, muncul mulai Stage &ge;2), &amp; <em>Juggernaut</em> (DMG 2, HP ${esc(6 + Math.max(0, stageNum - 3))}, khusus Stage &ge;3 gelombang akhir / Stage &ge;4).</div>
                <div class="vd-guide-item"><strong>Unit Deploy (Baris 0–2):</strong> <em>Sentinel</em> (1 AP, ${esc(VD_DEFENDER_SPECS.sentinel.maxHp)} HP, ${esc(VD_DEFENDER_SPECS.sentinel.dmg)} DMG), <em>Barrier</em> (1 AP, ${esc(VD_DEFENDER_SPECS.barrier.maxHp)} HP, blokir), <em>Aegis</em> (1 AP, ${esc(VD_DEFENDER_SPECS.aegis.maxHp)} HP, blokir + ${esc(VD_DEFENDER_SPECS.aegis.dmg)} DMG), <em>Railgun</em> (2 AP, ${esc(VD_DEFENDER_SPECS.railgun.maxHp)} HP, ${esc(VD_DEFENDER_SPECS.railgun.dmg)} DMG <strong>piercing</strong> semua musuh di jalur &ge; barisnya).</div>
                <div class="vd-guide-item"><strong>Strike (1 AP) &amp; Repair (2 AP):</strong> <em>Strike</em> memberi <strong>3 DMG</strong> ke musuh terdekat (baris terendah) di jalur itu. <em>Repair</em> memulihkan <strong>+3 HP</strong> Brankas (maks ${esc(maxVaultHp)}), maks 1&times;/stage.</div>
                <div class="vd-guide-item"><strong>Urutan Resolusi:</strong> Aksi pemain &rarr; Tembakan otomatis unit (Sentinel / Aegis / Railgun) &rarr; Gerak/serang musuh &rarr; Cek kekalahan &rarr; Gelombang baru / lanjut stage. Unit pertahanan &amp; kuota Repair direset tiap ganti stage.</div>
              </div>
            </details>

            <div class="vd-board-wrap" id="vd-board-wrap">
              <canvas class="vd-pbr-bg-canvas" aria-hidden="true"></canvas>
              <div class="vd-board-dom" id="vd-board-dom">${boardInnerHtml}</div>
              <canvas class="vd-pbr-fx-canvas" aria-hidden="true"></canvas>
              <div class="vd-cam-bar" id="vd-cam-bar" hidden>
                <div class="vd-cam-group vd-map-group" role="group" aria-label="Map arena 3D">
                  <button type="button" class="vd-cam-btn" data-vd-map="vault" aria-pressed="true">Vault</button>
                  <button type="button" class="vd-cam-btn" data-vd-map="lava" aria-pressed="false">Lava</button>
                  <button type="button" class="vd-cam-btn" data-vd-map="ocean" aria-pressed="false">Ocean</button>
                </div>
                <div class="vd-cam-group" role="group" aria-label="Preset kamera 3D">
                  <button type="button" class="vd-cam-btn" data-vd-cam="top" aria-pressed="false">Top</button>
                  <button type="button" class="vd-cam-btn" data-vd-cam="iso" aria-pressed="true">Iso</button>
                  <button type="button" class="vd-cam-btn" data-vd-cam="pov" aria-pressed="false">POV</button>
                </div>
                <div class="vd-cam-group vd-zoom-group" role="group" aria-label="Zoom kamera 3D">
                  <button type="button" class="vd-cam-btn" data-vd-zoom="out" aria-label="Perkecil tampilan">&minus;</button>
                  <button type="button" class="vd-cam-btn" data-vd-zoom="in" aria-label="Perbesar tampilan">+</button>
                  <button type="button" class="vd-cam-btn" data-vd-zoom="reset" aria-label="Reset zoom">Reset</button>
                </div>
              </div>
              <div class="vd-3d-viewport" hidden>
                <canvas class="vd-3d-canvas" aria-hidden="true" hidden></canvas>
                <div class="vd-3d-overlay" aria-hidden="true"></div>
              </div>
            </div>

            <div class="vd-tool-dock">
              <div class="vd-ap-bar ${remAp === 0 ? "is-empty" : ""}">
                <div class="vd-ap-left">
                  <span>AP tersisa: <strong>${esc(remAp)} / ${esc(maxAp)}</strong></span>
                  <span class="vd-ap-pips${apPopCls}" aria-label="Indikator AP">${apPips}</span>
                </div>
                <div class="vd-queue" id="vd-queue">${qHtml}</div>
              </div>
              <div class="vd-palette-row">
                <div class="vd-tool-group" role="group" aria-label="Alat taktis Vault Defense">
                  <button type="button" class="vd-tool-btn is-strike${activeTool === "strike" ? " is-active" : ""}" data-vd-tool="strike" aria-pressed="${activeTool === "strike" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}><span class="vd-tool-top"><span class="vd-tool-ico">${vdToolIconSvg("strike")}</span><span class="vd-tool-lbl">Strike</span></span><span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn is-sentinel${activeTool === "sentinel" ? " is-active" : ""}" data-vd-tool="sentinel" aria-pressed="${activeTool === "sentinel" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}><span class="vd-tool-top"><span class="vd-tool-ico">${vdToolIconSvg("sentinel")}</span><span class="vd-tool-lbl">Sentinel</span></span><span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn is-barrier${activeTool === "barrier" ? " is-active" : ""}" data-vd-tool="barrier" aria-pressed="${activeTool === "barrier" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}><span class="vd-tool-top"><span class="vd-tool-ico">${vdToolIconSvg("barrier")}</span><span class="vd-tool-lbl">Barrier</span></span><span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn is-aegis${activeTool === "aegis" ? " is-active" : ""}" data-vd-tool="aegis" aria-pressed="${activeTool === "aegis" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}><span class="vd-tool-top"><span class="vd-tool-ico">${vdToolIconSvg("aegis")}</span><span class="vd-tool-lbl">Aegis</span></span><span class="vd-cost-pill">1 AP</span></button>
                  <button type="button" class="vd-tool-btn is-railgun${activeTool === "railgun" ? " is-active" : ""}" data-vd-tool="railgun" aria-pressed="${activeTool === "railgun" ? "true" : "false"}" ${canFreezeAct ? "" : "disabled"}><span class="vd-tool-top"><span class="vd-tool-ico">${vdToolIconSvg("railgun")}</span><span class="vd-tool-lbl">Railgun</span></span><span class="vd-cost-pill">2 AP</span></button>
                  <button type="button" class="vd-tool-btn is-repair" data-vd-add='{"type":"repair"}' ${repairDisabled ? "disabled" : ""} title="${esc(repairReason)}"><span class="vd-tool-top"><span class="vd-tool-ico">${vdToolIconSvg("repair")}</span><span class="vd-tool-lbl">Repair</span></span><span class="vd-cost-pill">2 AP</span></button>
                </div>
                <div class="vd-palette-exec">
                  <button type="button" class="btn" id="btn-vd-undo" ${vdQueue.length && canFreezeAct ? "" : "disabled"}>Undo</button>
                  <button type="button" class="btn" id="btn-vd-clear" ${vdQueue.length ? "" : "disabled"}>Reset</button>
                  <button type="button" class="btn btn-primary" id="btn-vd-submit" ${canFreezeAct ? "" : "disabled"}>${esc(submitLabel)}</button>
                </div>
              </div>
              <div class="vd-preview-box" id="vd-turn-preview" aria-live="polite">${vdRenderTurnPreviewHtml(initialPreview)}</div>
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
                  <div class="vd-ctrl-title"><span>Pasang Unit (Deploy)</span><span class="vd-ctrl-cost">1–2 AP &middot; B0–B2</span></div>
                  <div class="vd-deploy-fields">
                    <label class="fld">Unit
                      <select id="vd-unit">
                        <option value="sentinel"${selUnit === "sentinel" ? " selected" : ""}>Sentinel (1 AP)</option>
                        <option value="barrier"${selUnit === "barrier" ? " selected" : ""}>Barrier (1 AP)</option>
                        <option value="aegis"${selUnit === "aegis" ? " selected" : ""}>Aegis (1 AP)</option>
                        <option value="railgun"${selUnit === "railgun" ? " selected" : ""}>Railgun (2 AP)</option>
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
                  <button type="button" class="btn" id="btn-vd-deploy" ${deployBlocked ? "disabled" : ""}>Tambah Deploy (${esc(selDeployCost)} AP)</button>
                  <p class="vd-hint ${deployBlocked && remAp >= selDeployCost && canFreezeAct ? "warn" : ""}">${esc(deployReason)}</p>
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
            </div></div>` + progGrid;
        } else if (rapid) {
          body = progGrid + headerMeta + renderRapidExam(cur, s.freeze_open);
        }
      }
    }

    return `
      <div class="card${rapid ? " rv-promotion" : ""}${advancedQuiz ? " aq-promotion" : ""}">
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
      bindAdvancedQuiz(promoQuizForm, curExam);
    }

    if (curExam && curExam.mode === "vault_defense") {
      // keep vdLastHudSnap across same-exam re-renders
    } else {
      vdLastHudSnap = null;
    }
    if (curExam && curExam.mode === "vault_defense") {
      const boardWrapEl = document.getElementById("vd-board-wrap");
      if (curExam.exam_id !== vdSeenJugExamId) {
        vdSeenJugExamId = curExam.exam_id || "";
        vdSeenJugIds = new Set();
      }
      const postCanvasEvents = vdPendingCanvasEvents ? vdPendingCanvasEvents.slice() : [];
      vdPendingCanvasEvents = null;
      postCanvasEvents.forEach((ev) => {
        if (ev && ev.kind === "juggernaut_spawn" && ev.id) {
          vdSeenJugIds.add(`${vdSeenJugExamId}:${ev.id}`);
        }
      });
      const spawnRow = Number(curExam.grid_rows || 4) - 1;
      (curExam.active_enemies || []).forEach((e) => {
        if (e && e.kind === "juggernaut" && Number(e.row) === spawnRow) {
          const jKey = `${vdSeenJugExamId}:${e.id || `${e.lane}:${e.row}`}`;
          if (!vdSeenJugIds.has(jKey)) {
            vdSeenJugIds.add(jKey);
            postCanvasEvents.push({ kind: "juggernaut_spawn", lane: Number(e.lane), row: Number(e.row), id: e.id || "" });
          }
        }
      });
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
          if (tool === "strike" || vdIsDeployUnit(tool)) {
            vdCanvasCtrl?.setHoverTarget?.(null);
            vdActiveTool = tool;
            if (vdIsDeployUnit(tool)) vdDeployUnit = tool;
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
          vdDeployUnit = vdIsDeployUnit(unitSel.value) ? unitSel.value : "sentinel";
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
        vdCanvasCtrl?.setHoverTarget?.(null);
      };

      const applyStrikePreview = (lane) => {
        clearStrikePreview();
        rootEl.querySelectorAll(`.vd-cell[data-vd-cell-lane="${lane}"]`).forEach((el) => {
          el.classList.add("vd-strike-lane-active");
        });
        const laneEnemies = (curExam.active_enemies || []).filter((e) => Number(e.lane) === lane);
        let nearestRow = null;
        if (laneEnemies.length) {
          nearestRow = Math.min(...laneEnemies.map((e) => Number(e.row)));
          const targetCell = rootEl.querySelector(`.vd-cell[data-vd-cell-lane="${lane}"][data-vd-cell-row="${nearestRow}"]`);
          if (targetCell) targetCell.classList.add("vd-strike-target");
        }
        if (s.freeze_open && getUsedAp() + 1 <= maxAp) {
          vdCanvasCtrl?.setHoverTarget?.({ tool: "strike", lane, targetRow: nearestRow });
        }
      };

      const clearGhostPreview = () => {
        rootEl.querySelectorAll(".vd-hover-ghost").forEach((el) => el.remove());
        rootEl.querySelectorAll(".vd-sight-hover").forEach((el) => el.classList.remove("vd-sight-hover", "is-pierce"));
        rootEl.querySelectorAll(".vd-hover-reticle").forEach((el) => el.classList.remove("vd-hover-reticle"));
        vdCanvasCtrl?.setHoverTarget?.(null);
      };

      const applyGhostPreview = (cell) => {
        clearGhostPreview();
        if (vdPlaybackActive) return;
        if (!vdIsDeployUnit(vdActiveTool)) return;
        const lane = parseInt(cell.dataset.vdCellLane, 10);
        const row = parseInt(cell.dataset.vdCellRow, 10);
        if (Number.isNaN(lane) || Number.isNaN(row)) return;
        const spec = VD_DEFENDER_SPECS[vdActiveTool];
        cell.classList.add("vd-hover-reticle");
        const ghost = document.createElement("div");
        ghost.className = "vd-hover-ghost";
        ghost.setAttribute("aria-hidden", "true");
        ghost.innerHTML = `${vdSpriteSvg(vdActiveTool)}<span>+ ${spec.label}</span>`;
        cell.appendChild(ghost);
        let targetRow = null;
        const targetRows = [];
        if (vdActiveTool === "railgun") {
          const maxRow = Number(curExam.grid_rows || 4) - 1;
          for (let r = row + 1; r <= maxRow; r += 1) {
            const sc = rootEl.querySelector(`.vd-cell[data-vd-cell-lane="${lane}"][data-vd-cell-row="${r}"]`);
            if (sc) sc.classList.add("vd-sight-hover", "is-pierce");
          }
          (curExam.active_enemies || [])
            .filter((e) => Number(e.lane) === lane && Number(e.row) >= row)
            .forEach((e) => targetRows.push(Number(e.row)));
        } else if (vdActiveTool === "sentinel" || vdActiveTool === "aegis") {
          const candidates = (curExam.active_enemies || []).filter((e) => Number(e.lane) === lane && Number(e.row) >= row);
          if (candidates.length) {
            targetRow = Math.min(...candidates.map((e) => Number(e.row)));
            for (let r = row + 1; r <= targetRow; r += 1) {
              const sc = rootEl.querySelector(`.vd-cell[data-vd-cell-lane="${lane}"][data-vd-cell-row="${r}"]`);
              if (sc) sc.classList.add("vd-sight-hover");
            }
          }
        }
        vdCanvasCtrl?.setHoverTarget?.({ tool: vdActiveTool, lane, row, targetRow, targetRows });
      };

      const handleCellActivate = (cell) => {
        if (!s.freeze_open || vdPlaybackActive) return;
        const act = cell.dataset.vdCellAct;
        const lane = parseInt(cell.dataset.vdCellLane, 10);
        const row = parseInt(cell.dataset.vdCellRow, 10);
        if (!act || Number.isNaN(lane) || Number.isNaN(row)) return;
        vdCanvasCtrl?.setHoverTarget?.(null);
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
          const chosenUnit = vdIsDeployUnit(vdActiveTool)
            ? vdActiveTool
            : (unitSel && vdIsDeployUnit(unitSel.value) ? unitSel.value : "sentinel");
          const unitCost = VD_DEFENDER_SPECS[chosenUnit].cost;
          if (getUsedAp() + unitCost > maxAp) {
            showToast(`AP tidak cukup (butuh ${unitCost} AP, tersisa ${Math.max(0, maxAp - getUsedAp())} AP).`, "warn");
            return;
          }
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

      const previewEl = document.getElementById("vd-turn-preview");
      const updateTurnPreview = (hoverAction = null) => {
        if (!previewEl) return;
        const est = vdEstimateTurnPreview(curExam, vdQueue, vdPlaybackActive ? null : hoverAction);
        previewEl.innerHTML = vdRenderTurnPreviewHtml(est);
      };

      const basePreview = vdEstimateTurnPreview(curExam, vdQueue, null);

      if (boardWrapEl) {
        const placeholder = boardWrapEl.querySelector(".vd-3d-canvas");
        if (vd3dCanvas) placeholder.parentElement.replaceWith(vd3dCanvas.parentElement);
        vd3dArena = {
          board: boardWrapEl,
          canvas: vd3dCanvas || placeholder,
          exam: curExam,
          meta: {
            queue: vdQueue.slice(), interactive: Boolean(s.freeze_open), enemyMaxHp: vdEnemyMaxHp,
            strikeTargets: basePreview.queuedStrikeCells,
            activeTool: vdIsDeployUnit(vdActiveTool) && maxAp - getUsedAp() >= VD_DEFENDER_SPECS[vdActiveTool].cost
              ? vdActiveTool : null,
          },
          activateCell: handleCellActivate,
          onHoverAction: updateTurnPreview,
        };
        boardWrapEl.addEventListener("click", (event) => {
          const viewBtn = event.target.closest("[data-vd-view]");
          if (viewBtn) {
            vdSaveView(viewBtn.dataset.vdView === "3d");
            vdSyncView();
            return;
          }
          const mapBtn = event.target.closest("[data-vd-map]");
          if (mapBtn) {
            const nextMap = vdSave3dMap(mapBtn.dataset.vdMap);
            vd3dCtrl?.setMap?.(nextMap);
            vdSyncMapControls(vd3dArena, nextMap);
            vdPlaySfx("ui");
            return;
          }
          const camBtn = event.target.closest("[data-vd-cam]");
          if (camBtn) {
            if (vd3dCtrl?.setPreset) {
              vd3dCtrl.setPreset(camBtn.dataset.vdCam);
              vdPlaySfx("ui");
            }
            return;
          }
          const zoomBtn = event.target.closest("[data-vd-zoom]");
          if (zoomBtn && vd3dCtrl) {
            const zStep = (window.VaultDefense3D && window.VaultDefense3D.ZOOM_STEP) || 0.16;
            const act = zoomBtn.dataset.vdZoom;
            if (act === "in") vd3dCtrl.zoomBy?.(zStep);
            else if (act === "out") vd3dCtrl.zoomBy?.(-zStep);
            else if (act === "reset") vd3dCtrl.resetZoom?.();
            vdPlaySfx("ui");
          }
        });
        vdSyncView();
        if (vdCanvasCtrl && postCanvasEvents.length) vdCanvasCtrl.emitTurnEvents(postCanvasEvents);
        if (postCanvasEvents.length) vd3dCtrl?.playFx?.(postCanvasEvents);
        boardWrapEl.addEventListener("touchend", () => {
          clearGhostPreview();
          clearStrikePreview();
        }, { passive: true });
        boardWrapEl.addEventListener("pointercancel", () => {
          clearGhostPreview();
          clearStrikePreview();
        });
      }

      const clearRepairPreview = () => {
        const vw = rootEl.querySelector(".vd-vault-wall");
        if (vw) vw.classList.remove("is-repair-hover");
        vdCanvasCtrl?.setHoverTarget?.(null);
      };
      rootEl.querySelectorAll(".vd-tool-btn.is-repair").forEach((btn) => {
        btn.addEventListener("mouseenter", () => {
          if (btn.disabled || vdPlaybackActive) return;
          const vw = rootEl.querySelector(".vd-vault-wall");
          if (vw) vw.classList.add("is-repair-hover");
          vdCanvasCtrl?.setHoverTarget?.({ tool: "repair" });
          updateTurnPreview({ type: "repair" });
        });
        btn.addEventListener("focus", () => {
          if (btn.disabled || vdPlaybackActive) return;
          const vw = rootEl.querySelector(".vd-vault-wall");
          if (vw) vw.classList.add("is-repair-hover");
          vdCanvasCtrl?.setHoverTarget?.({ tool: "repair" });
          updateTurnPreview({ type: "repair" });
        });
        btn.addEventListener("mouseleave", () => {
          clearRepairPreview();
          updateTurnPreview(null);
        });
        btn.addEventListener("blur", () => {
          clearRepairPreview();
          updateTurnPreview(null);
        });
      });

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
        const lane = parseInt(cell.dataset.vdCellLane, 10);
        const row = parseInt(cell.dataset.vdCellRow, 10);
        cell.addEventListener("mouseenter", () => {
          applyGhostPreview(cell);
          updateTurnPreview(vdHoverActionFromCell(cell, lane, row));
        });
        cell.addEventListener("focus", () => {
          applyGhostPreview(cell);
          updateTurnPreview(vdHoverActionFromCell(cell, lane, row));
        });
        cell.addEventListener("mouseleave", () => {
          clearGhostPreview();
          updateTurnPreview(null);
        });
        cell.addEventListener("blur", () => {
          clearGhostPreview();
          updateTurnPreview(null);
        });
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
        el.addEventListener("mouseenter", () => {
          applyStrikePreview(lane);
          updateTurnPreview(s.freeze_open && getUsedAp() + 1 <= maxAp ? { type: "strike", lane } : null);
        });
        el.addEventListener("focus", () => {
          applyStrikePreview(lane);
          updateTurnPreview(s.freeze_open && getUsedAp() + 1 <= maxAp ? { type: "strike", lane } : null);
        });
        el.addEventListener("mouseleave", () => {
          clearStrikePreview();
          updateTurnPreview(null);
        });
        el.addEventListener("blur", () => {
          clearStrikePreview();
          updateTurnPreview(null);
        });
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
          const rawUnit = document.getElementById("vd-unit").value;
          const chosenUnit = vdIsDeployUnit(rawUnit) ? rawUnit : "sentinel";
          const unitCost = VD_DEFENDER_SPECS[chosenUnit].cost;
          if (getUsedAp() + unitCost > maxAp) {
            showToast(`AP tidak cukup (butuh ${unitCost} AP, tersisa ${Math.max(0, maxAp - getUsedAp())} AP).`, "warn");
            return;
          }
          vdDeployUnit = chosenUnit;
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
      const undoBtn = document.getElementById("btn-vd-undo");
      if (undoBtn) {
        undoBtn.addEventListener("click", () => {
          if (vdPlaybackActive || !s.freeze_open) return;
          if (vdUndoLastAction(vdQueue)) {
            vdPlaySfx("ui");
            render(s);
          }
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

            rootEl.querySelectorAll("[data-vd-tool], [data-vd-add], #btn-vd-undo, #btn-vd-clear, #btn-vd-deploy").forEach((el) => {
              el.disabled = true;
            });

            vdPlayTurnSequence(boardEl, phases, {
              sameExam,
              stageCleared,
              onComplete: () => {
                if (stageCleared && sameExam) vdPlaySfx("stage_clear");
                else if (spawnedAny) vdPlaySfx("spawn");
                if (sameExam) vdPendingFx = finalFx;
                showToast(data.message || "Giliran diproses.", data.result && data.result.exam_passed === false ? "warn" : "ok");
                render(data.state);
              },
            });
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
      const hasCinema = Boolean(rootEl.querySelector(".vd-cinema-banner"));
      const hasStageClear = Boolean(rootEl.querySelector(".vd-stage-clear-banner"));
      const hasActiveFx = hasCinema || hasStageClear || rootEl.querySelector(".vd-phase-banner, .vd-fx-float, .vd-fx-beam, .vd-fx-sparks, .vd-fx-hit, .vd-fx-hitstop, .vd-fx-spawn, .vd-fx-deploy, .vd-fx-recoil, .vd-fx-advance, .vd-fx-lunge, .vd-fx-vault-heal, .vd-fx-vault-dmg");
      if (hasActiveFx) {
        vdFxTimerId = setTimeout(() => {
          rootEl.querySelectorAll(".vd-cinema-banner, .vd-phase-banner, .vd-stage-clear-banner, .vd-fx-float, .vd-fx-beam, .vd-fx-sparks").forEach((el) => el.remove());
          rootEl.querySelectorAll(".vd-fx-hit, .vd-fx-hitstop, .vd-fx-spawn, .vd-fx-deploy, .vd-fx-recoil, .vd-fx-advance, .vd-fx-lunge, .vd-fx-vault-heal, .vd-fx-vault-dmg").forEach((el) => {
            el.classList.remove("vd-fx-hit", "vd-fx-hitstop", "vd-fx-spawn", "vd-fx-deploy", "vd-fx-recoil", "vd-fx-advance", "vd-fx-lunge", "vd-fx-vault-heal", "vd-fx-vault-dmg");
          });
          vdFxTimerId = null;
        }, hasCinema ? 1350 : (hasStageClear ? 950 : 620));
      }
    }

    if (curExam && curExam.mode === "rapid_validation") bindRapidExam(curExam);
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
          <h3>Pengaturan Ujian Promosi (Vault Defense)</h3>
          <div class="grid">
            <label class="fld">Jumlah Stage Junior (1–6)<input type="number" id="cfg-vd-junior-stages" value="${esc(cfg.vault_defense_junior_stages ?? 2)}" min="1" max="6" required /></label>
            <label class="fld">Jumlah Stage Senior (1–6)<input type="number" id="cfg-vd-senior-stages" value="${esc(cfg.vault_defense_senior_stages ?? 3)}" min="1" max="6" required /></label>
          </div>
          <p class="brand-sub" style="margin:6px 0 0;">Batas waktu menyesuaikan otomatis (&plusmn;90s per stage dari default Junior 2 stage = 300s / Senior 3 stage = 420s, min 180s) dan hanya berlaku untuk ujian baru.</p>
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
            vault_defense_junior_stages: parseInt(document.getElementById("cfg-vd-junior-stages").value, 10),
            vault_defense_senior_stages: parseInt(document.getElementById("cfg-vd-senior-stages").value, 10),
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
    vdUnmountCanvasLayer();
    vd3dArena = null;
    if (s.mode === "admin") {
      vdPendingCanvasEvents = null;
      renderAdmin(s);
    } else {
      renderWorker(s);
    }
    if (!vd3dArena) vdUnmount3d();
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


@router.get("/assets/work_office_vd3d.js")
def office_vault_defense_3d_asset():
    return FileResponse(
        Path(__file__).with_name("assets") / "work_office_vd3d.js",
        media_type="application/javascript; charset=utf-8",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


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
