"""
bank_portal.py: Antarmuka web independen Celeste Bank & Payment Gateway (mode simulasi).
- Terpisah 100% dari logika/akun AI Studio (/app).
- Hanya mengimpor bank_service & ui_theme.
- Dipasang di route /bank pada server utama lewat main.py.
"""
import html
import inspect
import logging
import math
import uuid
from datetime import datetime, timezone
from typing import List

import gradio as gr

from bank_benefits_engine import has_feature_access
from bank_admin_features import (
    AUDIT_HEADERS,
    MONTHLY_FEE_PREVIEW_HEADERS,
    OVERRIDE_LOG_HEADERS,
    OVERRIDE_MODE_CHOICES,
    TERM_DEPOSIT_ADMIN_HEADERS,
    TERM_DEPOSIT_CUSTOMER_HEADERS,
    TIER_CHOICES,
    format_audit_rows,
    format_monthly_fee_preview_rows,
    format_override_log_rows,
    format_term_deposit_rows,
    format_tier_cell,
    render_admin_market_monitor_html,
    render_admin_term_deposit_overview_html,
    render_admin_tier_overview_html,
    render_arrears_friction_html,
    render_arrears_simulation_table_html,
    render_audit_totals_md,
    render_customer_term_deposit_preview_html,
    render_customer_term_deposit_rules_html,
    render_monthly_fee_impact_html,
    render_monthly_fee_preview_html,
    render_monthly_fee_summary_md,
    render_term_deposit_contracts_html,
    render_tier_config_summary_md,
)
from bank_premium_features import (
    FEATURE_ANALYTICS,
    FEATURE_GOALS,
    FEATURE_STATEMENT,
    _format_month_label,
    allocate_savings_goal,
    create_savings_goal,
    delete_savings_goal,
    generate_monthly_statement_files,
    get_financial_analytics_report,
    get_monthly_statement_report,
    list_savings_goals,
    update_savings_goal,
)
from bank_priority_features import (
    FEATURE_ADV_REPORTS,
    FEATURE_ADVISOR,
    FEATURE_FX,
    FEATURE_INVEST,
    FEATURE_WEALTH,
    FX_REFERENCE_RATES,
    INVESTMENT_INSTRUMENTS,
    advance_market_simulation_day,
    convert_currency,
    generate_advanced_report_files,
    get_admin_market_overview,
    get_fx_reference_rates,
    get_fx_wallet_report,
    get_investment_portfolio_report,
    get_personal_advisor_report,
    get_wealth_dashboard_report,
    trade_investment,
)
from bank_term_deposit_engine import (
    DEFAULT_EARLY_BREAK_PENALTY_PCT,
    DEFAULT_MAX_ACTIVE_PER_ACCOUNT,
    DEFAULT_MIN_PRINCIPAL_RP,
    DEFAULT_TERM_DEPOSIT_CONFIG,
    DEFAULT_TERM_DEPOSIT_TENORS,
    DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO,
)
from bank_tier_engine import (
    ARREARS_CONFIRM_PHRASE,
    DEFAULT_FX_SPREAD_PCT,
    DEFAULT_INVEST_FEE_PCT,
    DEFAULT_MAX_ARREARS_MONTHS,
    DEFAULT_MONTHLY_ADMIN_FEE_RP,
    DEFAULT_TIER_CONFIG,
    MAX_ARREARS_MONTHS,
    MAX_MONTHLY_ADMIN_FEE_RP,
    MIN_ARREARS_MONTHS,
    get_arrears_risk_level,
)
from bank_service import (
    MAX_TRANSFER_PER_TX,
    attach_bank_session_to_vault,
    break_term_deposit_early,
    create_demo_card,
    deposit_wallet,
    execute_monthly_admin_fee,
    format_rupiah,
    get_admin_transaction_audit,
    get_bank_browser_state_secret,
    get_bank_session_user,
    get_bank_settings,
    get_bank_snapshot,
    get_bank_treasury_report,
    get_monthly_admin_fee_stats,
    get_revealed_card_details,
    get_term_deposit_config,
    get_term_deposit_summary,
    get_tier_config,
    has_bank_admin,
    link_dummy_card,
    list_admin_audit_log,
    list_bank_accounts_for_authority,
    list_bank_vault_accounts,
    list_term_deposits,
    login_bank_user,
    logout_all_bank_vault_accounts,
    logout_bank_user,
    logout_bank_vault_account,
    mature_or_settle_term_deposit,
    open_term_deposit,
    override_customer_tier,
    preview_monthly_admin_fee,
    preview_transfer_quote,
    push_test_otp,
    register_bank_customer,
    release_customer_tier_override,
    require_bank_session,
    reset_tier_config_to_default,
    resolve_bank_vault_boot,
    set_bank_account_block,
    setup_first_bank_admin,
    switch_bank_vault_account,
    transfer_between_users,
    update_bank_settings,
    update_monthly_admin_fee_config,
    update_term_deposit_config,
    update_tier_config,
)
from numeric_input import parse_whole_number
from account_dropdown import AccountDropdown
from ui_theme import BANK_CSS, BANK_THEME, DARK_MODE_HEAD, UI_ENHANCE_JS, format_status_html, render_empty_state_html, render_status_html


_logger = logging.getLogger(__name__)

def _safe_bank_session(session_token: str):
    """Ambil user sesi bank tanpa melempar exception mentah saat sesi habis."""
    if not session_token:
        return False, "Sesi bank belum aktif atau telah berakhir. Silakan masuk kembali."
    try:
        return True, require_bank_session(session_token)
    except gr.Error:
        return False, "Sesi bank tidak valid atau telah berakhir. Silakan masuk kembali."
    except Exception:
        _logger.exception("Gagal memvalidasi sesi Celeste Bank")
        return False, "Sesi bank tidak dapat diperiksa. Silakan coba lagi."


def _bank_session_expired_toast(msg: str = "Sesi bank telah berakhir. Silakan masuk kembali."):
    gr.Warning(msg)
    return format_status_html(f"**Perhatian:** {msg}")


# ═══════════════════════════════════════════════════════════════
# HELPER RENDER HTML & TABEL
# ═══════════════════════════════════════════════════════════════

def _format_time_short(iso_str: str) -> str:
    if not iso_str:
        return "-"
    try:
        return datetime.fromisoformat(iso_str).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return str(iso_str)


def _preview_quote_from_snapshot(snapshot: dict, amount_raw=10_000) -> dict | None:
    if not isinstance(snapshot, dict) or snapshot.get("role") == "bank_admin":
        return None
    if amount_raw is None or str(amount_raw).strip() == "":
        return None
    try:
        amount = parse_whole_number(amount_raw)
    except ValueError:
        return None
    if not 1 <= amount <= MAX_TRANSFER_PER_TX:
        return None

    tier = snapshot.get("tier") if isinstance(snapshot.get("tier"), dict) else {}
    settings = snapshot.get("settings") if isinstance(snapshot.get("settings"), dict) else {}
    base_fee_rp = max(0, int(settings.get("transfer_fee_rp", 0)))
    tax_pct = max(0.0, float(settings.get("transfer_tax_pct", 0.0)))
    q_lim = int(tier.get("monthly_free_transfers_limit", 0))
    q_used = int(tier.get("monthly_free_transfers_used", 0))
    q_rem = int(tier.get("monthly_free_transfers_remaining", max(0, q_lim - q_used)))
    fee_waived = bool(q_lim > 0 and q_used < q_lim and base_fee_rp > 0)
    eff_fee = 0 if fee_waived else base_fee_rp
    tax_rp = max(0, int(round(amount * tax_pct / 100.0))) if tax_pct > 0 else 0
    return {
        "amount_rp": amount,
        "base_fee_rp": base_fee_rp,
        "fee_waived": fee_waived,
        "effective_fee_rp": eff_fee,
        "tax_pct": tax_pct,
        "tax_rp": tax_rp,
        "total_debit_rp": amount + eff_fee + tax_rp,
        "tier_id": str(tier.get("tier_id", "regular")),
        "tier_label": str(tier.get("tier_label", "Regular")),
        "quota": {
            "limit": q_lim,
            "used": q_used,
            "remaining": q_rem,
        },
    }


def _render_transfer_preview_html(quote: dict | None) -> str:
    if not isinstance(quote, dict):
        return """
        <div class="cb-trf-preview">
            <div class="cb-trf-preview-head">Estimasi Rincian Transfer</div>
            <div class="cb-trf-row"><span>Masukkan nominal transfer (&gt; Rp 0) untuk melihat estimasi biaya admin, kuota gratis tier, dan pajak terpisah.</span></div>
        </div>
        """

    amt_str = html.escape(format_rupiah(quote.get("amount_rp", 0)))
    base_fee_rp = int(quote.get("base_fee_rp", 0))
    eff_fee_rp = int(quote.get("effective_fee_rp", 0))
    fee_waived = bool(quote.get("fee_waived", False))
    tax_pct = float(quote.get("tax_pct", 0.0))
    tax_rp = int(quote.get("tax_rp", 0))
    total_str = html.escape(format_rupiah(quote.get("total_debit_rp", 0)))
    t_lbl = html.escape(str(quote.get("tier_label", "Regular")))
    quota = quote.get("quota") if isinstance(quote.get("quota"), dict) else {}
    q_lim = int(quota.get("limit", 0))
    q_rem = int(quota.get("remaining", 0))

    if fee_waived:
        fee_html = (
            f'<span class="cb-trf-strike">{html.escape(format_rupiah(base_fee_rp))}</span>'
            f'<span class="cb-trf-free-badge">GRATIS &mdash; Kuota {t_lbl} ({q_rem} / {q_lim} tersisa)</span>'
        )
    else:
        fee_html = f'<strong>{html.escape(format_rupiah(eff_fee_rp))}</strong>'
        if q_lim > 0 and q_rem <= 0:
            fee_html += f' <span class="cb-trf-tax-note">(kuota gratis {q_lim}/{q_lim} habis)</span>'

    tax_html = (
        f'<strong>{html.escape(format_rupiah(tax_rp))}</strong>'
        f'<span class="cb-trf-tax-note">(terpisah dari biaya admin)</span>'
    )
    return f"""
    <div class="cb-trf-preview">
        <div class="cb-trf-preview-head">Estimasi Rincian Transfer &bull; Tier {t_lbl}</div>
        <div class="cb-trf-row"><span>Nominal Transfer</span><strong>{amt_str}</strong></div>
        <div class="cb-trf-row"><span>Biaya Admin Transfer</span><span>{fee_html}</span></div>
        <div class="cb-trf-row"><span>Pajak Transfer ({tax_pct:g}%)</span><span>{tax_html}</span></div>
        <div class="cb-trf-row cb-trf-total"><span>Total Debit Rekening</span><span>{total_str}</span></div>
    </div>
    """


def _render_tier_banner_html(tier_info: dict | None) -> str:
    if not isinstance(tier_info, dict):
        return ""
    tid = str(tier_info.get("tier_id", "regular")).lower()
    tlabel = html.escape(str(tier_info.get("tier_label", "Regular")))
    avg_bal = int(tier_info.get("avg_balance_30d_rp", 0))
    avg_str = html.escape(format_rupiah(avg_bal))
    snap_days = int(tier_info.get("snapshot_days_count", 0))
    is_fallback = bool(tier_info.get("used_current_balance_fallback", True))
    avg_note = (
        f"Saldo saat ini (fallback sementara • {snap_days}/30 hari snapshot)"
        if is_fallback
        else f"Rata-rata 30 hari ({snap_days} hari snapshot)"
    )

    cb_pct = float(tier_info.get("cashback_rate_pct", 0.0))
    cb_total = int(tier_info.get("cashback_total_rp", 0))
    q_lim = int(tier_info.get("monthly_free_transfers_limit", 0))
    q_rem = int(tier_info.get("monthly_free_transfers_remaining", 0))
    card_badge = html.escape(str(tier_info.get("card_badge", "DEBIT VIRTUAL")).title())
    amount_to_next = int(tier_info.get("amount_to_next_tier_rp", 0))

    tcfg = get_tier_config()
    prem_min = int(tier_info.get("premium_min_balance_rp", tcfg.get("premium_min_balance_rp", 20_000_000)))
    prio_min = int(tier_info.get("priority_min_balance_rp", tcfg.get("priority_min_balance_rp", 75_000_000)))
    prem_quota_cfg = int(tcfg.get("monthly_free_transfers", {}).get("premium", 20))
    grace_total_days = max(1, int(tier_info.get("grace_period_days", tcfg.get("downgrade_grace_days", 30))))

    if tid == "regular":
        prog_pct = min(100.0, max(0.0, (avg_bal / max(1.0, float(prem_min))) * 100.0))
        prog_left = f"Progres menuju Tier <strong>Premium</strong> ({prog_pct:.1f}%)"
        prog_right = f"Butuh <strong>+{html.escape(format_rupiah(amount_to_next))}</strong> lagi (min. {html.escape(format_rupiah(prem_min))})"
        fill_cls = "cb-tier-fill-regular"
    elif tid == "premium":
        span = max(1.0, float((prio_min + 1) - prem_min))
        prog_pct = min(100.0, max(0.0, ((avg_bal - prem_min) / span) * 100.0))
        prog_left = f"Progres menuju Tier <strong>Priority</strong> ({prog_pct:.1f}%)"
        prog_right = f"Butuh <strong>+{html.escape(format_rupiah(amount_to_next))}</strong> lagi (&gt; {html.escape(format_rupiah(prio_min))})"
        fill_cls = "cb-tier-fill-premium"
    else:
        prog_pct = 100.0
        prog_left = "<strong>Tier Tertinggi Tercapai (Priority • 100%)</strong>"
        prog_right = "Seluruh benefit eksklusif &amp; Infinite Debit aktif"
        fill_cls = "cb-tier-fill-priority"

    q_val_txt = f"{q_rem} / {q_lim} tersisa" if q_lim > 0 else "0 / 0"
    q_sub_txt = "Bebas biaya admin bulan ini" if q_lim > 0 else f"Upgrade ke Premium untuk {prem_quota_cfg}/bln"
    cb_sub_txt = f"Terkumpul: {format_rupiah(cb_total)}" if cb_total > 0 else "Khusus pembelian & langganan"

    flags = tier_info.get("enabled_feature_labels") or []
    flags_html = ""
    if flags:
        chips = "".join(f'<span class="cb-tier-flag-chip">{html.escape(f)}</span>' for f in flags)
        flags_html = f'<div class="cb-tier-flags">{chips}</div>'

    grace_html = ""
    pending_lbl = tier_info.get("downgrade_pending_label")
    if pending_lbl:
        days_rem = int(tier_info.get("grace_days_remaining", 0))
        g_pct = min(100.0, max(0.0, (days_rem / float(grace_total_days)) * 100.0))
        exp_str = html.escape(str(tier_info.get("downgrade_grace_expires_at", "")))
        grace_html = (
            f'<div class="cb-grace-warn">'
            f'Masa tenggang downgrade aktif: tersisa <strong>{days_rem} / {grace_total_days} hari</strong> (s/d {exp_str}) '
            f'sebelum tier turun ke <strong>{html.escape(str(pending_lbl))}</strong>. '
            f'Naikkan kembali saldo rata-rata 30 hari untuk membatalkan penurunan.'
            f'<div class="cb-grace-bar-track"><div class="cb-grace-bar-fill" style="width:{g_pct:.1f}%;"></div></div>'
            f'</div>'
        )

    banner_mod = f" cb-tier-banner-{tid}" if tid in ("premium", "priority") else ""
    pill_mod = f"cb-tier-{tid}" if tid in ("regular", "premium", "priority") else "cb-tier-regular"
    return f"""
    <div class="cb-tier-banner{banner_mod}">
        <div class="cb-tier-head">
            <div>
                <span class="cb-tier-pill {pill_mod}">Tier {tlabel}</span>
                <span class="cb-tier-meta" style="margin-left:8px;"><strong>{avg_str}</strong> &bull; {html.escape(avg_note)}</span>
            </div>
            <div class="cb-tier-meta">Varian Kartu: <strong>{card_badge}</strong></div>
        </div>
        <div class="cb-tier-progress-wrap">
            <div class="cb-tier-progress-meta"><span>{prog_left}</span><span>{prog_right}</span></div>
            <div class="cb-tier-progress-track"><div class="cb-tier-progress-fill {fill_cls}" style="width:{prog_pct:.1f}%;"></div></div>
        </div>
        <div class="cb-tier-benefits-row">
            <div class="cb-tier-benefit-item">
                <div class="cb-tier-benefit-lbl">Kuota Transfer Gratis</div>
                <div class="cb-tier-benefit-val">{html.escape(q_val_txt)}</div>
                <div class="cb-tier-benefit-sub">{html.escape(q_sub_txt)}</div>
            </div>
            <div class="cb-tier-benefit-item">
                <div class="cb-tier-benefit-lbl">Cashback Pembelian</div>
                <div class="cb-tier-benefit-val">{cb_pct:g}%</div>
                <div class="cb-tier-benefit-sub">{html.escape(cb_sub_txt)}</div>
            </div>
            <div class="cb-tier-benefit-item">
                <div class="cb-tier-benefit-lbl">Varian Kartu Debit</div>
                <div class="cb-tier-benefit-val">{card_badge}</div>
                <div class="cb-tier-benefit-sub">Otomatis mengikuti tier</div>
            </div>
        </div>
        {flags_html}
        {grace_html}
    </div>
    """


_TREND_CUSTOMER_MAX_MUTATIONS = 500
_TREND_TREASURY_MAX_MUTATIONS = 1000
_TREND_MAX_CHART_POINTS = 60


def _parse_strict_trend_int(raw) -> int | None:
    """Terima hanya int eksak (tolak bool, float, str, None, objek lain)."""
    if type(raw) is int:
        return raw
    return None


def _parse_trend_timestamp(raw) -> tuple[datetime | None, str | None]:
    """Parse timestamp ISO (kompatibel Python 3.10 untuk akhiran 'Z') tanpa geser zona."""
    if not isinstance(raw, str):
        return None, None
    text = raw.strip()
    if not text:
        return None, None
    if text[-1] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None, None
    return dt, dt.date().isoformat()


def _format_recorded_date_id(date_key: str | None) -> str:
    if not date_key:
        return "Tanpa tanggal"
    parts = str(date_key).split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        return f"{parts[2]}/{parts[1]}/{parts[0]}"
    return str(date_key)


def _downsample_trend_points(points: list[dict], max_points: int = _TREND_MAX_CHART_POINTS) -> tuple[list[dict], bool]:
    """Ringkas titik grafik agar tetap ringan sambil menjaga awal, akhir, min, dan maks."""
    n = len(points)
    cap = max(2, int(max_points))
    if n <= cap:
        return list(points), False

    min_idx = min(range(n), key=lambda i: points[i]["balance_rp"])
    max_idx = max(range(n), key=lambda i: points[i]["balance_rp"])
    selected = {0, n - 1, min_idx, max_idx}
    if len(selected) < cap:
        step = (n - 1) / float(cap - 1)
        for slot in range(cap):
            if len(selected) >= cap:
                break
            idx = max(0, min(n - 1, int(round(slot * step))))
            selected.add(idx)
    if len(selected) < cap:
        for idx in range(n):
            if len(selected) >= cap:
                break
            selected.add(idx)
    indices = sorted(selected)
    if len(indices) > cap:
        mandatory = sorted({0, n - 1})
        extras = [i for i in (min_idx, max_idx) if i not in mandatory]
        indices = sorted((mandatory + extras)[:cap])
    return [points[i] for i in indices], True


def build_balance_trend_series(
    mutations,
    *,
    max_mutations: int = _TREND_CUSTOMER_MAX_MUTATIONS,
    max_points: int = _TREND_MAX_CHART_POINTS,
) -> dict:
    """Bangun seri tren saldo kronologis murni di memori (tanpa lock/I/O)."""
    retention_limit = max(1, int(max_mutations))
    point_cap = max(2, int(max_points))
    if not isinstance(mutations, list):
        mutations = []

    truncated_by_retention = len(mutations) > retention_limit
    window = mutations[:retention_limit]

    valid_records = []
    skipped_count = 0
    for orig_idx, item in enumerate(window):
        if not isinstance(item, dict):
            skipped_count += 1
            continue
        bal = _parse_strict_trend_int(item.get("balance_after_rp"))
        if bal is None:
            skipped_count += 1
            continue
        dt, date_key = _parse_trend_timestamp(item.get("time"))
        valid_records.append((orig_idx, dt, date_key, bal))

    if not valid_records:
        return {
            "valid_count": 0,
            "skipped_count": skipped_count,
            "retention_limit": retention_limit,
            "truncated_by_retention": truncated_by_retention,
            "points": [],
            "ordered_balances": [],
            "start_balance_rp": None,
            "end_balance_rp": None,
            "min_balance_rp": None,
            "max_balance_rp": None,
            "delta_rp": None,
            "grouped_by_date": False,
            "distinct_dates_count": 0,
            "start_date": None,
            "end_date": None,
            "sampled": False,
        }

    parsed_dts = [r[1] for r in valid_records if r[1] is not None]
    all_aware = bool(parsed_dts) and all(dt.tzinfo is not None for dt in parsed_dts)

    def _sort_key(rec):
        orig_idx, dt, _date_key, _bal = rec
        if dt is not None:
            dt_key = dt.astimezone(timezone.utc) if all_aware else dt.replace(tzinfo=None)
            return (1, dt_key, -orig_idx)
        return (0, datetime.min, -orig_idx)

    ordered = sorted(valid_records, key=_sort_key)
    ordered_balances = [r[3] for r in ordered]
    start_balance_rp = ordered_balances[0]
    end_balance_rp = ordered_balances[-1]
    min_balance_rp = min(ordered_balances)
    max_balance_rp = max(ordered_balances)
    delta_rp = end_balance_rp - start_balance_rp

    valid_dates = [r[2] for r in ordered if r[2]]
    distinct_dates = list(dict.fromkeys(valid_dates))
    distinct_dates_count = len(distinct_dates)
    start_date = valid_dates[0] if valid_dates else None
    end_date = valid_dates[-1] if valid_dates else None

    if distinct_dates_count >= 2:
        grouped_by_date = True
        raw_points: List[dict] = []
        for _orig_idx, _dt, date_key, bal in ordered:
            bkey = date_key or "__UNDATED__"
            if raw_points and raw_points[-1]["bucket_key"] == bkey:
                raw_points[-1]["balance_rp"] = bal
                raw_points[-1]["count"] += 1
            else:
                raw_points.append({
                    "bucket_key": bkey,
                    "date_key": date_key,
                    "label": _format_recorded_date_id(date_key),
                    "balance_rp": bal,
                    "count": 1,
                })
    else:
        grouped_by_date = False
        raw_points = [
            {
                "bucket_key": date_key or "__UNDATED__",
                "date_key": date_key,
                "label": _format_recorded_date_id(date_key),
                "balance_rp": bal,
                "count": 1,
            }
            for _orig_idx, _dt, date_key, bal in ordered
        ]

    points, sampled = _downsample_trend_points(raw_points, max_points=point_cap)
    return {
        "valid_count": len(ordered),
        "skipped_count": skipped_count,
        "retention_limit": retention_limit,
        "truncated_by_retention": truncated_by_retention,
        "points": points,
        "ordered_balances": ordered_balances,
        "start_balance_rp": start_balance_rp,
        "end_balance_rp": end_balance_rp,
        "min_balance_rp": min_balance_rp,
        "max_balance_rp": max_balance_rp,
        "delta_rp": delta_rp,
        "grouped_by_date": grouped_by_date,
        "distinct_dates_count": distinct_dates_count,
        "start_date": start_date,
        "end_date": end_date,
        "sampled": sampled,
    }


def _render_balance_trend_svg(points: list[dict], *, aria_label: str) -> str:
    w, h = 640.0, 150.0
    pad_x, pad_top, pad_bot = 18.0, 18.0, 18.0
    plot_w = w - pad_x * 2.0
    plot_h = h - pad_top - pad_bot
    mid_y = pad_top + plot_h * 0.5
    base_y = pad_top + plot_h
    safe_aria = html.escape(str(aria_label or "Grafik tren saldo"), quote=True)

    grid_svg = (
        f'<line class="cb-trend-grid-line" x1="{pad_x:.1f}" y1="{pad_top:.1f}" x2="{w - pad_x:.1f}" y2="{pad_top:.1f}"/>'
        f'<line class="cb-trend-grid-line" x1="{pad_x:.1f}" y1="{mid_y:.1f}" x2="{w - pad_x:.1f}" y2="{mid_y:.1f}"/>'
        f'<line class="cb-trend-grid-line" x1="{pad_x:.1f}" y1="{base_y:.1f}" x2="{w - pad_x:.1f}" y2="{base_y:.1f}"/>'
    )

    if len(points) == 1:
        cx = w * 0.5
        body_svg = (
            f'<line class="cb-trend-line cb-trend-line-single" x1="{pad_x:.1f}" y1="{mid_y:.1f}" x2="{w - pad_x:.1f}" y2="{mid_y:.1f}"/>'
            f'<circle class="cb-trend-dot-halo" cx="{cx:.1f}" cy="{mid_y:.1f}" r="9"/>'
            f'<circle class="cb-trend-dot" cx="{cx:.1f}" cy="{mid_y:.1f}" r="4.5"/>'
        )
    else:
        vals = [p["balance_rp"] for p in points]
        lo = min(vals)
        hi = max(vals)
        span = hi - lo
        count = len(points)
        zero_svg = ""
        anchor_y = base_y
        if lo < 0 < hi:
            y_zero = pad_top + (1.0 - (0 - lo) / span) * plot_h
            anchor_y = y_zero
            zero_svg = (
                f'<line class="cb-trend-zero-line" x1="{pad_x:.1f}" y1="{y_zero:.1f}" '
                f'x2="{w - pad_x:.1f}" y2="{y_zero:.1f}"/>'
            )

        coords = []
        for idx, val in enumerate(vals):
            x = pad_x + (idx / float(count - 1)) * plot_w
            y = mid_y if span == 0 else pad_top + (1.0 - (val - lo) / span) * plot_h
            coords.append((x, y))

        line_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        first_x, first_y = coords[0]
        last_x, last_y = coords[-1]
        area_d = (
            f"M {first_x:.1f},{anchor_y:.1f} L "
            + " L ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
            + f" L {last_x:.1f},{anchor_y:.1f} Z"
        )
        body_svg = (
            f"{zero_svg}"
            f'<path class="cb-trend-area" d="{area_d}"/>'
            f'<polyline class="cb-trend-line" points="{line_pts}"/>'
            f'<circle class="cb-trend-dot-start" cx="{first_x:.1f}" cy="{first_y:.1f}" r="3.5"/>'
            f'<circle class="cb-trend-dot-halo" cx="{last_x:.1f}" cy="{last_y:.1f}" r="8"/>'
            f'<circle class="cb-trend-dot" cx="{last_x:.1f}" cy="{last_y:.1f}" r="4.2"/>'
        )

    return (
        f'<svg class="cb-trend-svg" viewBox="0 0 640 150" preserveAspectRatio="xMidYMid meet" '
        f'role="img" aria-label="{safe_aria}">'
        f"{grid_svg}{body_svg}"
        f"</svg>"
    )


def _render_balance_trend_card_html(
    series: dict,
    *,
    title: str,
    empty_message: str,
    scope_label: str,
    aria_label: str,
) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    valid_count = int(series.get("valid_count", 0) or 0)
    skipped_count = int(series.get("skipped_count", 0) or 0)

    if valid_count <= 0:
        skip_note = (
            f" ({skipped_count} entri tidak valid dilewati.)"
            if skipped_count > 0
            else ""
        )
        return (
            '<div class="cb-trend-panel cb-trend-flat">'
            '<div class="cb-trend-head">'
            '<div>'
            f'<div class="cb-trend-title">{esc(title)}</div>'
            f'<div class="cb-trend-sub">Jendela riwayat: {esc(scope_label)} &bull; tanggal tercatat</div>'
            '</div>'
            '<span class="cb-trend-badge cb-trend-badge-flat">Belum ada data</span>'
            '</div>'
            f'<div class="cb-trend-empty">{esc(empty_message)}</div>'
            f'<div class="cb-trend-foot">Menampilkan saldo berdasarkan tanggal tercatat pada riwayat di memori.{esc(skip_note)}</div>'
            '</div>'
        )

    delta_rp = int(series["delta_rp"])
    if delta_rp > 0:
        dir_cls = "cb-trend-up"
        badge_cls = "cb-trend-badge-up"
        badge_txt = f"+{format_rupiah(delta_rp)}"
    elif delta_rp < 0:
        dir_cls = "cb-trend-down"
        badge_cls = "cb-trend-badge-down"
        badge_txt = format_rupiah(delta_rp)
    else:
        dir_cls = "cb-trend-flat"
        badge_cls = "cb-trend-badge-flat"
        badge_txt = "Stabil (Rp 0)"

    start_date_txt = _format_recorded_date_id(series.get("start_date"))
    end_date_txt = _format_recorded_date_id(series.get("end_date"))
    distinct_dates = int(series.get("distinct_dates_count", 0) or 0)
    date_meta = (
        f"{distinct_dates} tanggal tercatat"
        if distinct_dates > 0
        else "tanpa tanggal tercatat"
    )
    center_axis_txt = (
        "Rentang tanggal tercatat"
        if series.get("grouped_by_date")
        else "Tanggal tercatat"
    )
    grouping_note = (
        "Titik grafik diringkas ke saldo akhir per tanggal tercatat"
        if series.get("grouped_by_date")
        else "Titik grafik menampilkan urutan kronologis mutasi"
    )
    foot_parts = [f"{grouping_note} ({scope_label})."]
    if series.get("sampled"):
        foot_parts.append(f"Ditampilkan {len(series['points'])} titik representatif (awal, akhir, terendah, tertinggi).")
    if series.get("truncated_by_retention"):
        foot_parts.append(f"Dibatasi {int(series['retention_limit'])} mutasi terbaru di memori.")
    if skipped_count > 0:
        foot_parts.append(f"{skipped_count} entri tidak valid dilewati.")

    svg_html = _render_balance_trend_svg(series["points"], aria_label=aria_label)

    return (
        f'<div class="cb-trend-panel {dir_cls}">'
        '<div class="cb-trend-head">'
        '<div>'
        f'<div class="cb-trend-title">{esc(title)}</div>'
        f'<div class="cb-trend-sub">{valid_count} mutasi valid &bull; {esc(date_meta)} &bull; {esc(scope_label)}</div>'
        '</div>'
        f'<span class="cb-trend-badge {badge_cls}">{esc(badge_txt)}</span>'
        '</div>'
        '<div class="cb-trend-chart-wrap">'
        f'{svg_html}'
        '<div class="cb-trend-axis">'
        f'<span>{esc(start_date_txt)}</span>'
        f'<span class="cb-trend-axis-mid">{esc(center_axis_txt)}</span>'
        f'<span>{esc(end_date_txt)}</span>'
        '</div>'
        '</div>'
        '<div class="cb-trend-kpi-grid">'
        f'<div class="cb-trend-kpi-card"><div class="cb-trend-kpi-label">Saldo Awal</div><div class="cb-trend-kpi-val">{esc(format_rupiah(series["start_balance_rp"]))}</div></div>'
        f'<div class="cb-trend-kpi-card"><div class="cb-trend-kpi-label">Terendah</div><div class="cb-trend-kpi-val">{esc(format_rupiah(series["min_balance_rp"]))}</div></div>'
        f'<div class="cb-trend-kpi-card"><div class="cb-trend-kpi-label">Tertinggi</div><div class="cb-trend-kpi-val">{esc(format_rupiah(series["max_balance_rp"]))}</div></div>'
        f'<div class="cb-trend-kpi-card"><div class="cb-trend-kpi-label">Saldo Akhir</div><div class="cb-trend-kpi-val">{esc(format_rupiah(series["end_balance_rp"]))}</div></div>'
        '</div>'
        f'<div class="cb-trend-foot">{esc(" ".join(foot_parts))}</div>'
        '</div>'
    )


def _render_customer_balance_trend_html(snapshot: dict | None) -> str:
    mutations = snapshot.get("mutations") if isinstance(snapshot, dict) else []
    series = build_balance_trend_series(
        mutations,
        max_mutations=_TREND_CUSTOMER_MAX_MUTATIONS,
    )
    return _render_balance_trend_card_html(
        series,
        title="Tren Saldo Rupiah",
        empty_message="Belum ada riwayat mutasi valid untuk menampilkan grafik tren saldo Rupiah.",
        scope_label="maks. 500 mutasi terbaru",
        aria_label="Grafik tren saldo Rupiah nasabah",
    )


def _render_admin_treasury_trend_html(treasury: dict | None) -> str:
    mutations = treasury.get("mutations") if isinstance(treasury, dict) else []
    series = build_balance_trend_series(
        mutations,
        max_mutations=_TREND_TREASURY_MAX_MUTATIONS,
    )
    return _render_balance_trend_card_html(
        series,
        title="Tren Saldo Kas Bank (Treasury)",
        empty_message="Belum ada riwayat mutasi treasury valid untuk menampilkan grafik tren saldo Kas Bank.",
        scope_label="maks. 1.000 mutasi treasury terbaru",
        aria_label="Grafik tren saldo Kas Bank",
    )


def _render_stats_html(snapshot: dict) -> str:
    card_status = "Aktif" if snapshot.get("card") else "Belum Diterbitkan"
    otp_count = int(snapshot.get("active_otp_count", 0))
    tier_banner = _render_tier_banner_html(snapshot.get("tier"))
    trend_html = _render_customer_balance_trend_html(snapshot)
    return f"""
    {tier_banner}
    <div class="cb-stats-grid">
        <div class="cb-stat-card">
            <div class="cb-stat-label">Saldo Rekening Virtual</div>
            <div class="cb-stat-value">{html.escape(format_rupiah(snapshot['balance_rp']))}</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pemasukan Hari Ini</div>
            <div class="cb-stat-value">{html.escape(format_rupiah(snapshot['earned_today_rp']))}</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Status Kartu Debit</div>
            <div class="cb-stat-value">{html.escape(card_status)}</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Kode OTP Aktif</div>
            <div class="cb-stat-value">{otp_count} kode</div>
        </div>
    </div>
    {trend_html}
    """


def _render_debit_card_html(snapshot: dict, revealed_card: dict | None = None) -> str:
    card = snapshot.get("card")
    tier = snapshot.get("tier") if isinstance(snapshot.get("tier"), dict) else {}
    bal_text = html.escape(format_rupiah(snapshot["balance_rp"]))
    card_type = str((card or {}).get("card_type") or tier.get("card_type") or "STANDARD").upper()

    skin_cls = "cb-debit-card"
    tier_badge = "DEBIT VIRTUAL"
    tier_sub = "Standard Debit"
    if card_type == "PLATINUM":
        skin_cls = "cb-debit-card cb-debit-card-platinum"
        tier_badge = "PLATINUM DEBIT"
        tier_sub = "Celeste Platinum"
    elif card_type == "INFINITE":
        skin_cls = "cb-debit-card cb-debit-card-infinite"
        tier_badge = "INFINITE DEBIT"
        tier_sub = "Celeste Infinite"

    if card:
        bank_name = html.escape(card.get("bank_name", "Celeste Bank"))
        holder = html.escape(card.get("holder_name") or snapshot["username"].upper())
        last4 = html.escape(card.get("last4", "0000"))
        expiry = html.escape(card.get("expiry", "--/--"))
        if revealed_card:
            masked_number = html.escape(revealed_card.get("card_number_formatted", f"9999 •••• •••• {last4}"))
            cvv_display = html.escape(str(revealed_card.get("cvv", "•••")))
            cvv_cls = "cb-card-meta-val cb-card-cvv-val"
        else:
            masked_number = f"9999 &bull;&bull;&bull;&bull; &bull;&bull;&bull;&bull; {last4}"
            cvv_display = "&bull;&bull;&bull;"
            cvv_cls = "cb-card-meta-val"
        badge = tier_badge
    else:
        bank_name = "Celeste Bank"
        holder = html.escape(snapshot["username"].upper())
        expiry = "--/--"
        masked_number = "BELUM ADA KARTU AKTIF"
        cvv_display = "---"
        cvv_cls = "cb-card-meta-val"
        badge = "NONAKTIF"

    acc_num = str(snapshot.get("account_number") or "").strip()
    if acc_num and acc_num != "-":
        acc_num_esc = html.escape(acc_num)
        acc_row_html = (
            '<div class="cb-card-acc-row">'
            f'<span>No. Rekening: <span class="cb-card-acc-num">{acc_num_esc}</span></span>'
            f'<button type="button" class="ci-copy-btn ci-copy-btn-on-dark" data-ci-copy="{acc_num_esc}" '
            'data-ci-copy-label="Salin No. Rekening" aria-label="Salin nomor rekening">Salin No. Rekening</button>'
            '</div>'
        )
    else:
        acc_row_html = ""

    raw_card_digits = ""
    if card and revealed_card:
        raw_card_digits = "".join(
            ch for ch in str(revealed_card.get("card_number_formatted") or revealed_card.get("card_number") or "")
            if ch.isdigit()
        )
    if raw_card_digits:
        card_num_html = (
            '<div class="cb-card-number-row">'
            f'<div class="cb-card-number">{masked_number}</div>'
            f'<button type="button" class="ci-copy-btn ci-copy-btn-on-dark" data-ci-copy="{html.escape(raw_card_digits)}" '
            'data-ci-copy-label="Salin No. Kartu" aria-label="Salin nomor kartu debit">Salin No. Kartu</button>'
            '</div>'
        )
    else:
        card_num_html = f'<div class="cb-card-number">{masked_number}</div>'

    return f"""
    <div class="{skin_cls}">
        <div class="cb-card-top">
            <div>
                <div class="cb-bank-brand">{bank_name}</div>
                <span class="cb-card-tier-sub">{html.escape(tier_sub)}</span>
            </div>
            <div class="cb-card-badge">{badge}</div>
        </div>
        {acc_row_html}
        <div class="cb-chip"></div>
        {card_num_html}
        <div class="cb-card-bottom">
            <div>
                <div class="cb-card-meta-label">Pemegang Kartu</div>
                <div class="cb-card-meta-val">{holder}</div>
            </div>
            <div style="text-align: right;">
                <div class="cb-card-meta-label">Berlaku Hingga</div>
                <div class="cb-card-meta-val">{expiry}</div>
            </div>
            <div style="text-align: right;">
                <div class="cb-card-meta-label">CVV</div>
                <div class="{cvv_cls}">{cvv_display}</div>
            </div>
        </div>
        <div class="cb-card-balance-row">
            <span class="cb-card-meta-label">Saldo Tersedia</span>
            <span class="cb-card-balance-val">{bal_text}</span>
        </div>
    </div>
    """


def _card_toggle_btn_update(snapshot: dict, revealed: bool = False):
    has_card = bool(snapshot.get("card"))
    label = "Sembunyikan Nomor & CVV" if revealed else "Perlihatkan Nomor & CVV"
    return gr.update(visible=has_card, value=label)


def _render_card_info_md(snapshot: dict) -> str:
    acc_num = snapshot.get("account_number", "-")
    base_acc = f"**Nomor Rekening Anda:** `{acc_num}` *(bagikan untuk menerima transfer atau ditautkan sebagai rekening merchant)*\n\n"
    card = snapshot.get("card")
    if not card:
        return base_acc + (
            "Anda belum memiliki kartu debit virtual. "
            "Gunakan panel **Aktivasi Kartu Virtual Otomatis** di bawah untuk menerbitkan kartu simulasi."
        )
    holder = card.get("holder_name") or snapshot["username"].upper()
    base = base_acc + (
        f"**Kartu Terhubung:** `9999 •••• •••• {card['last4']}` &bull; "
        f"**Pemegang:** `{holder}` &bull; "
        f"**Berlaku s/d:** `{card['expiry']}`"
    )
    if not card.get("has_full_details"):
        base += (
            "\n\n*Catatan: Kartu ini belum memiliki detail 16 digit & CVV terenkripsi penuh. "
            "Klik **Terbitkan Kartu Virtual Baru** atau simpan ulang kartu manual.*"
        )
    return base


def _render_transfer_policy_md(settings: dict, tier_info: dict | None = None) -> str:
    fee = format_rupiah(settings.get("transfer_fee_rp", 0))
    tax = float(settings.get("transfer_tax_pct", 0.0))
    quota_note = ""
    if isinstance(tier_info, dict):
        q_lim = int(tier_info.get("monthly_free_transfers_limit", 0))
        q_rem = int(tier_info.get("monthly_free_transfers_remaining", 0))
        t_lbl = str(tier_info.get("tier_label", "Regular"))
        if q_lim > 0:
            quota_note = (
                f"\n\n**Kuota Transfer Gratis ({t_lbl}):** tersisa **{q_rem} / {q_lim}** bulan ini "
                "*(membebaskan **Biaya Admin**; **Pajak Transfer** tetap dihitung & dicatat terpisah)*."
            )
        else:
            tcfg = get_tier_config()
            pq = int(tcfg.get("monthly_free_transfers", {}).get("premium", 20))
            prq = int(tcfg.get("monthly_free_transfers", {}).get("priority", 100))
            quota_note = (
                f"\n\n**Tier Aktif ({t_lbl}):** upgrade ke **Premium** ({pq} gratis/bln) "
                f"atau **Priority** ({prq} gratis/bln) untuk bebas biaya admin."
            )
    return (
        f"**Kebijakan Biaya Transfer Aktif:** Biaya Admin **{fee}** per transaksi &bull; "
        f"Pajak Transfer **{tax:g}%** dari nominal *(dicatat terpisah sebagai `BIAYA_TRANSFER` & `PAJAK_TRANSFER`)*. "
        "Anda dapat mengirim ke sesama nasabah menggunakan **username bank** atau **nomor rekening `8801-XXXX-XXXX`**."
        + quota_note
    )


def _render_otp_inbox_html(inbox: List[dict]) -> str:
    if not inbox:
        return """
        <div class="cb-otp-empty">
            <strong>Belum Ada Pesan Verifikasi</strong><br/>
            Kode OTP 6 digit untuk otorisasi pembayaran merchant (seperti AI Studio) akan ditampilkan di halaman ini.
        </div>
        """

    status_map = {
        "active": ("Aktif", "cb-otp-active", ""),
        "used": ("Terpakai", "cb-otp-used", " cb-otp-card-inactive"),
        "expired": ("Kedaluwarsa", "cb-otp-expired", " cb-otp-card-inactive"),
    }

    cards_html = []
    for msg in inbox:
        st_key = msg.get("status", "expired")
        st_label, st_cls, card_mod = status_map.get(st_key, ("Kedaluwarsa", "cb-otp-expired", " cb-otp-card-inactive"))
        title = html.escape(msg.get("title", "Verifikasi Keamanan Transaksi"))
        context = html.escape(msg.get("context", ""))
        code = html.escape(msg.get("code", "------"))
        created = html.escape(_format_time_short(msg.get("created_at", "")))
        expires = html.escape(_format_time_short(msg.get("expires_at", "")))
        msg_id = html.escape(msg.get("id", ""))

        if st_key == "active":
            code_block_html = (
                '<div class="cb-otp-code-row">'
                f'<div class="cb-otp-code">{code}</div>'
                f'<button type="button" class="ci-copy-btn" data-ci-copy="{code}" '
                f'data-ci-copy-label="Salin Kode" aria-label="Salin kode OTP {code}">Salin Kode</button>'
                '</div>'
            )
        else:
            code_block_html = f'<div class="cb-otp-code">{code}</div>'

        cards_html.append(
            f"""
            <div class="cb-otp-card{card_mod}">
                <div class="cb-otp-card-top">
                    <div class="cb-otp-title">{title}</div>
                    <div class="cb-otp-status {st_cls}">{st_label}</div>
                </div>
                <div class="cb-otp-context">{context}</div>
                {code_block_html}
                <div class="cb-otp-meta">ID Pesan: {msg_id} &bull; Diterima: {created} &bull; Berlaku hingga: {expires}</div>
            </div>
            """
        )
    return f'<div class="cb-otp-list">{"".join(cards_html)}</div>'


_MUTATION_TYPE_LABELS = {
    "PAYROLL_SALARY": "PAYROLL_SALARY · Gaji Kantor",
    "PAYROLL_TAX": "PAYROLL_TAX · Pajak Payroll",
    "CENTRAL_BANK_LOAN_IN": "CENTRAL_BANK_LOAN_IN · Pinjaman Bank Sentral",
    "CENTRAL_BANK_INTEREST": "CENTRAL_BANK_INTEREST · Bunga Bank Sentral",
    "CENTRAL_BANK_REPAYMENT": "CENTRAL_BANK_REPAYMENT · Pelunasan Pokok Bank Sentral",
}


def _format_mutations(mutations: List[dict], keyword: str = "", limit: int = 0) -> list:
    kw = (keyword or "").strip().lower()
    rows = []
    for m in mutations:
        desc = str(m.get("description", ""))
        tx_type = str(m.get("type", ""))
        tx_display = _MUTATION_TYPE_LABELS.get(tx_type.upper(), tx_type)
        ts = _format_time_short(m.get("time", ""))
        if kw and (
            kw not in desc.lower()
            and kw not in tx_type.lower()
            and kw not in tx_display.lower()
            and kw not in ts.lower()
        ):
            continue
        amt = int(m.get("amount_rp", 0))
        amt_str = f"+{format_rupiah(amt)}" if amt > 0 else format_rupiah(amt)
        rows.append([
            ts,
            tx_display,
            desc,
            amt_str,
            format_rupiah(m.get("balance_after_rp", 0)),
        ])
        if limit > 0 and len(rows) >= limit:
            break
    return rows


def _render_admin_stats_html(treasury: dict) -> str:
    trend_html = _render_admin_treasury_trend_html(treasury)
    return f"""
    <div class="cb-stats-grid">
        <div class="cb-stat-card">
            <div class="cb-stat-label">Saldo Kas Bank (Treasury)</div>
            <div class="cb-stat-value">{html.escape(format_rupiah(treasury.get('balance_rp', 0)))}</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Pendapatan Kas Hari Ini</div>
            <div class="cb-stat-value">{html.escape(format_rupiah(treasury.get('earned_today_rp', 0)))}</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Nasabah Aktif</div>
            <div class="cb-stat-value">{int(treasury.get('active_customers_count', 0))} akun</div>
        </div>
        <div class="cb-stat-card">
            <div class="cb-stat-label">Akun Diblokir</div>
            <div class="cb-stat-value">{int(treasury.get('blocked_customers_count', 0))} akun</div>
        </div>
    </div>
    {trend_html}
    {render_admin_tier_overview_html(treasury)}
    """


def _render_treasury_summary_md(treasury: dict) -> str:
    cb_net = int(treasury.get("treasury_cashback_net_rp", 0))
    cb_out = abs(int(treasury.get("treasury_cashback_total_rp", 0)))
    cb_rev = int(treasury.get("treasury_cashback_reversal_total_rp", 0))
    cb_loan_in = int(treasury.get("central_bank_loan_in_total_rp", 0) or 0)
    cb_interest_out = abs(int(treasury.get("central_bank_interest_total_rp", 0) or 0))
    cb_repayment_out = abs(int(treasury.get("central_bank_repayment_total_rp", 0) or 0))
    return (
        f"**Saldo Kas Bank (Treasury):** **{format_rupiah(treasury.get('balance_rp', 0))}**\n\n"
        f"- Total Pajak Langganan (Ditanggung Pembeli): **{format_rupiah(treasury.get('subscription_tax_total_rp', 0))}**\n"
        f"- Total Biaya Admin Transfer P2P: **{format_rupiah(treasury.get('transfer_fee_total_rp', 0))}**\n"
        f"- Total Biaya Admin Bulanan: **{format_rupiah(treasury.get('monthly_admin_fee_total_rp', 0))}**\n"
        f"- Total Pajak Transfer P2P: **{format_rupiah(treasury.get('transfer_tax_total_rp', 0))}**\n"
        f"- Total Pajak Payroll (/work/office): **{format_rupiah(treasury.get('payroll_tax_total_rp', 0))}**\n"
        f"- Total Potongan Fee Cashout Shop: **{format_rupiah(treasury.get('shop_cashout_fee_total_rp', 0))}**\n"
        f"- Total Spread Top-up Shop: **{format_rupiah(treasury.get('shop_topup_spread_total_rp', 0))}**\n"
        f"- Total Spread Multi-Currency FX: **{format_rupiah(treasury.get('fx_spread_total_rp', 0))}**\n"
        f"- Total Biaya Transaksi Investasi: **{format_rupiah(treasury.get('invest_fee_total_rp', 0))}**\n"
        f"- Cashback Promo Keluar dari Kas Bank (Bersih): **{format_rupiah(cb_net)}** "
        f"*(keluar {format_rupiah(cb_out)} − reversal {format_rupiah(cb_rev)})*\n"
        f"- Akumulasi Promo Cashback Historis (`promo_cashback_total_rp`): **{format_rupiah(treasury.get('promo_cashback_total_rp', 0))}** "
        "*(dapat memuat promo sebelum integrasi Kas Bank)*"
        f"\n- Arus Bank Sentral *(non-pendapatan organik)*: "
        f"Pinjaman Masuk **{format_rupiah(cb_loan_in)}** · "
        f"Bunga Dibayar **{format_rupiah(cb_interest_out)}** · "
        f"Pelunasan Pokok **{format_rupiah(cb_repayment_out)}**"
    )


def _build_authority_view(session_token: str, treasury_keyword: str = ""):
    accounts = list_bank_accounts_for_authority(session_token)
    acc_rows = []
    target_choices = []
    for a in accounts:
        # Tampilkan hanya rekening nasabah (bank_admin dipisahkan murni sebagai Otoritas & Kas Bank)
        if a["role"] == "bank_admin":
            continue
        status_str = f"DIBLOKIR ({a['block_reason']})" if a["blocked"] else "AKTIF"
        card_str = f"•••• {a['card_last4']}" if a["has_card"] else "-"
        acc_rows.append([
            a["username"],
            a["account_number"],
            "NASABAH",
            format_tier_cell(a),
            format_rupiah(a["balance_rp"]),
            card_str,
            status_str,
        ])
        label = f"{a['username']} ({a['account_number']})" + (" [DIBLOKIR]" if a["blocked"] else "")
        target_choices.append((label, a["username"]))

    treasury = get_bank_treasury_report(session_token)
    admin_stats_html = _render_admin_stats_html(treasury)
    treasury_md = _render_treasury_summary_md(treasury)
    treasury_rows = _format_mutations(treasury["mutations"], keyword=treasury_keyword, limit=200)
    settings = get_bank_settings()
    return (
        admin_stats_html,
        acc_rows,
        gr.update(choices=target_choices, value=None),
        treasury_md,
        treasury_rows,
        float(settings.get("subscription_tax_pct", 11.0)),
        int(settings.get("transfer_fee_rp", 2500)),
        float(settings.get("transfer_tax_pct", 0.0)),
        bool(settings.get("allow_bank_registration", True)),
    )


def _auth_mode_updates():
    has_adm = has_bank_admin()
    reg_open = bool(get_bank_settings().get("allow_bank_registration", True))
    reg_note = (
        "Buka rekening Celeste Bank baru yang terpisah dari akun AI Studio."
        if reg_open
        else "Pendaftaran nasabah baru sedang ditutup oleh Admin Celeste Bank."
    )
    return (
        gr.update(visible=not has_adm),
        gr.update(visible=has_adm),
        reg_note,
    )


LOAD_TAB_USER_BANK_JS = (
    "(vid, _pref) => [vid, (function(){"
    "try { return sessionStorage.getItem('ci_tab_user_bank') || ''; }"
    "catch(e) { return ''; }"
    "})()]"
)
SAVE_TAB_USER_BANK_JS = (
    "(uname) => {"
    "try { if (uname) sessionStorage.setItem('ci_tab_user_bank', uname);"
    "else sessionStorage.removeItem('ci_tab_user_bank'); } catch(e) {}"
    "}"
)


def _build_bank_switcher_updates(vault_id: str, active_username: str):
    accounts = list_bank_vault_accounts(vault_id)
    choices = [(a["label"], a["username"]) for a in accounts]
    selected = active_username if any(a["username"] == active_username for a in accounts) else None
    return (
        gr.update(choices=choices, value=selected),
        gr.update(visible=(len(accounts) > 1)),
    )


# ═══════════════════════════════════════════════════════════════
# HELPER RENDER TAHAP 3 (ANALITIK, TARGET TABUNGAN, E-STATEMENT)
# ═══════════════════════════════════════════════════════════════

def _render_locked_feature_html(
    feature_title: str,
    feature_desc: str,
    bullets: List[str],
    tier_info: dict | None = None,
) -> str:
    tcfg = get_tier_config()
    prem_min = int((tier_info or {}).get("premium_min_balance_rp", tcfg.get("premium_min_balance_rp", 20_000_000)))
    cur_label = html.escape(str((tier_info or {}).get("tier_label", "Regular")))
    need_rp = int((tier_info or {}).get("amount_to_next_tier_rp", prem_min))
    prem_min_str = html.escape(format_rupiah(prem_min))
    need_txt = (
        f"Butuh <strong>+{html.escape(format_rupiah(need_rp))}</strong> saldo rata-rata 30 hari lagi untuk naik ke <strong>Tier Premium</strong> (min. {prem_min_str})."
        if str((tier_info or {}).get("tier_id", "regular")) == "regular"
        else f"Pertahankan saldo rata-rata 30 hari minimal <strong>{prem_min_str}</strong> untuk membuka akses penuh."
    )
    items_html = "".join(f"<span>&#10003; {html.escape(b)}</span>" for b in bullets)
    return f"""
    <div class="cb-locked-card">
        <span class="cb-locked-badge">Khusus Tier Premium &amp; Priority</span>
        <h3 class="cb-locked-title">{html.escape(feature_title)}</h3>
        <p class="cb-locked-desc">{html.escape(feature_desc)}</p>
        <div class="cb-locked-list">{items_html}</div>
        <div class="cb-locked-note">
            Tier Anda saat ini: <strong>{cur_label}</strong> &bull; {need_txt}
        </div>
    </div>
    """


def _render_analytics_html(report: dict | None) -> str:
    if not isinstance(report, dict) or not report.get("allowed"):
        return ""
    inflow = int(report.get("total_inflow_rp", 0))
    outflow = int(report.get("total_outflow_rp", 0))
    net = int(report.get("net_cashflow_rp", 0))
    net_cls = "cb-analytics-pos" if net >= 0 else "cb-analytics-neg"
    net_str = f"+{format_rupiah(net)}" if net > 0 else format_rupiah(net)
    tax_total = int(report.get("total_tax_rp", 0))
    tax_trf = int(report.get("transfer_tax_rp", 0))
    tax_pay = int(report.get("payment_tax_rp", 0))
    fee_total = int(report.get("transfer_admin_fee_rp", 0))
    svc_fee_total = int(report.get("monthly_admin_fee_rp", 0))
    cb_net = int(report.get("cashback_net_rp", 0))
    cf_max = max(1, inflow, outflow)
    in_pct = round((inflow / cf_max) * 100.0, 1)
    out_pct = round((outflow / cf_max) * 100.0, 1)

    out_bars = []
    for c in report.get("outflow_categories", []):
        out_bars.append(
            f'<div class="cb-bar-row">'
            f'<div class="cb-bar-meta"><span>{html.escape(c["label"])}</span>'
            f'<strong>{html.escape(format_rupiah(c["amount_rp"]))} ({c["pct"]:g}%)</strong></div>'
            f'<div class="cb-bar-track"><div class="cb-bar-fill cb-bar-{html.escape(c["color"])}" style="width:{c["pct"]}%;"></div></div>'
            f'</div>'
        )
    in_bars = []
    for c in report.get("inflow_categories", []):
        in_bars.append(
            f'<div class="cb-bar-row">'
            f'<div class="cb-bar-meta"><span>{html.escape(c["label"])}</span>'
            f'<strong>{html.escape(format_rupiah(c["amount_rp"]))} ({c["pct"]:g}%)</strong></div>'
            f'<div class="cb-bar-track"><div class="cb-bar-fill cb-bar-{html.escape(c["color"])}" style="width:{c["pct"]}%;"></div></div>'
            f'</div>'
        )

    trend_rows = []
    series = report.get("monthly_series", [])
    t_max = max([1] + [max(int(x["inflow_rp"]), int(x["outflow_rp"])) for x in series])
    for s in series:
        ip = round((int(s["inflow_rp"]) / t_max) * 100.0, 1)
        op = round((int(s["outflow_rp"]) / t_max) * 100.0, 1)
        lbl = html.escape(_format_month_label(s["month_key"]))
        trend_rows.append(
            f'<div class="cb-bar-row">'
            f'<div class="cb-bar-meta"><strong>{lbl}</strong>'
            f'<span>Masuk {html.escape(format_rupiah(s["inflow_rp"]))} &bull; Keluar {html.escape(format_rupiah(s["outflow_rp"]))}</span></div>'
            f'<div class="cb-bar-track" style="margin-bottom:4px;"><div class="cb-bar-fill cb-bar-inflow" style="width:{ip}%;"></div></div>'
            f'<div class="cb-bar-track"><div class="cb-bar-fill cb-bar-outflow" style="width:{op}%;"></div></div>'
            f'</div>'
        )
    trend_box = (
        f'<div class="cb-chart-box" style="margin-top:12px;">'
        f'<div class="cb-chart-title">Tren Arus Kas Bulanan (Hingga 6 Bulan Terakhir)</div>'
        f'{"".join(trend_rows)}</div>'
        if trend_rows
        else ""
    )

    return f"""
    <div class="cb-analytics-grid">
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Total Pemasukan ({html.escape(report['month_label'])})</div>
            <div class="cb-analytics-val cb-analytics-pos">+{html.escape(format_rupiah(inflow))}</div>
            <div class="cb-analytics-sub">{int(report['tx_count'])} transaksi pada periode ini</div>
        </div>
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Total Pengeluaran</div>
            <div class="cb-analytics-val cb-analytics-neg">-{html.escape(format_rupiah(outflow))}</div>
            <div class="cb-analytics-sub">Termasuk pajak &amp; biaya admin terpisah</div>
        </div>
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Arus Kas Bersih</div>
            <div class="cb-analytics-val {net_cls}">{html.escape(net_str)}</div>
            <div class="cb-analytics-sub">Selisih pemasukan &minus; pengeluaran</div>
        </div>
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Cashback Bersih Diterima</div>
            <div class="cb-analytics-val cb-analytics-pos">+{html.escape(format_rupiah(cb_net))}</div>
            <div class="cb-analytics-sub">Benefit eksklusif Tier {html.escape(str(report.get('tier_label', 'Premium')))}</div>
        </div>
    </div>
    <div class="cb-split-callout">
        <strong>Pemisahan Pajak vs Biaya Administrasi (Audit-Ready):</strong>
        Total Pajak <strong>{html.escape(format_rupiah(tax_total))}</strong>
        (Pajak Transfer: <strong>{html.escape(format_rupiah(tax_trf))}</strong> &bull;
        Pajak Pembelian/Langganan: <strong>{html.escape(format_rupiah(tax_pay))}</strong>)
        &mdash; <em>terpisah sepenuhnya dari</em> Total Biaya Admin Transfer:
        <strong>{html.escape(format_rupiah(fee_total))}</strong>
        &bull; Biaya Admin &amp; Layanan Bank:
        <strong>{html.escape(format_rupiah(svc_fee_total))}</strong>.
    </div>
    <div class="cb-chart-box" style="margin-bottom:12px;">
        <div class="cb-chart-title">Perbandingan Arus Kas (Pemasukan vs Pengeluaran)</div>
        <div class="cb-bar-row">
            <div class="cb-bar-meta"><span>Pemasukan</span><strong>{html.escape(format_rupiah(inflow))}</strong></div>
            <div class="cb-bar-track"><div class="cb-bar-fill cb-bar-inflow" style="width:{in_pct}%;"></div></div>
        </div>
        <div class="cb-bar-row">
            <div class="cb-bar-meta"><span>Pengeluaran</span><strong>{html.escape(format_rupiah(outflow))}</strong></div>
            <div class="cb-bar-track"><div class="cb-bar-fill cb-bar-outflow" style="width:{out_pct}%;"></div></div>
        </div>
    </div>
    <div class="cb-chart-grid">
        <div class="cb-chart-box">
            <div class="cb-chart-title">Distribusi Pengeluaran per Kategori</div>
            {"".join(out_bars)}
        </div>
        <div class="cb-chart-box">
            <div class="cb-chart-title">Distribusi Pemasukan per Kategori</div>
            <div class="cb-analytics-sub" style="margin-bottom:8px;">Catatan: mutasi <code>DEPOSIT</code> bersifat simulasi (tidak mengurangi Kas Bank) dan dipisahkan dari pendapatan kerja.</div>
            {"".join(in_bars)}
        </div>
    </div>
    {trend_box}
    """


def _format_analytics_table_rows(report: dict | None) -> list:
    if not isinstance(report, dict) or not report.get("allowed"):
        return []
    return [
        ["Pemasukan", "Deposit Simulasi", format_rupiah(report.get("deposit_simulation_rp", 0)), "DEPOSIT (Mode Simulasi — tidak mengurangi Kas Bank)"],
        ["Pemasukan", "Gaji Kantor (/work/office)", format_rupiah(report.get("payroll_salary_rp", 0)), "PAYROLL_SALARY (Gaji bersih setelah pajak payroll)"],
        ["Pemasukan", "Pendapatan Kerja", format_rupiah(report.get("work_income_rp", 0)), "Gaji, misi, cashout Shop & pemasukan kerja lainnya"],
        ["Pemasukan", "Transfer Masuk", format_rupiah(report["transfer_in_rp"]), "TRANSFER_IN"],
        ["Pemasukan", "Cashback Diterima (Bruto)", format_rupiah(report["cashback_gross_rp"]), "Benefit tier pembelian/langganan"],
        ["Pemasukan", "Refund & Settlement", format_rupiah(report["refund_and_settlement_rp"]), "REFUND / SETTLEMENT"],
        ["Pengeluaran", "Transfer Keluar (Pokok)", format_rupiah(report["transfer_out_principal_rp"]), "TRANSFER_OUT (tanpa biaya/pajak)"],
        ["Pengeluaran", "Pembelian / Langganan (Pokok)", format_rupiah(report["purchase_principal_rp"]), "Harga pokok sebelum pajak"],
        ["Pengeluaran", "Pajak Transfer", format_rupiah(report["transfer_tax_rp"]), "PAJAK_TRANSFER (terpisah)"],
        ["Pengeluaran", "Pajak Pembelian / Langganan", format_rupiah(report["payment_tax_rp"]), "Porsi pajak PAYMENT (terpisah)"],
        ["Pengeluaran", "Biaya Admin Transfer", format_rupiah(report["transfer_admin_fee_rp"]), "BIAYA_TRANSFER (terpisah dari pajak)"],
        ["Pengeluaran", "Biaya Admin & Layanan Bank", format_rupiah(report.get("monthly_admin_fee_rp", 0)), "MONTHLY_ADMIN_FEE (terpisah dari Deposit & pendapatan kerja)"],
        ["Pemasukan", "Pengembalian Pokok Deposito", format_rupiah(report.get("term_deposit_principal_return_rp", 0)), "TERM_DEPOSIT_MATURE_PRINCIPAL / TERM_DEPOSIT_BREAK_EARLY"],
        ["Pemasukan", "Bunga Deposito Berjangka", format_rupiah(report.get("term_deposit_interest_rp", 0)), "TERM_DEPOSIT_INTEREST"],
        ["Pengeluaran", "Penempatan Deposito Berjangka", format_rupiah(report.get("term_deposit_open_rp", 0)), "TERM_DEPOSIT_OPEN"],
        ["Pengeluaran", "Penalti Pencairan Dini Deposito", format_rupiah(report.get("term_deposit_penalty_rp", 0)), "TERM_DEPOSIT_PENALTY"],
        ["Pengeluaran", "Lainnya & Reversal Cashback", format_rupiah(report["other_outflow_rp"] + report["cashback_reversal_rp"]), "SLOT_BET / CASHBACK_REVERSAL"],
    ]


def _render_goals_summary_html(summary: dict | None) -> str:
    if not isinstance(summary, dict) or not summary.get("allowed"):
        return ""
    over = int(summary.get("over_allocated_rp", 0))
    warn_html = (
        f'<div class="cb-goal-warn">'
        f'Perhatian: Total alokasi virtual melebihi saldo utama sebesar <strong>{html.escape(format_rupiah(over))}</strong> '
        f'karena transaksi keluar terbaru. Tarik sebagian earmark untuk menyeimbangkan.'
        f'</div>'
        if over > 0
        else ""
    )
    return warn_html + f"""
    <div class="cb-goal-summary">
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Saldo Utama Utuh</div>
            <div class="cb-analytics-val">{html.escape(format_rupiah(summary['balance_rp']))}</div>
            <div class="cb-analytics-sub">Rata-rata 30 hari tidak terpengaruh goal</div>
        </div>
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Total Dana Teralokasi (Earmark)</div>
            <div class="cb-analytics-val cb-analytics-pos">{html.escape(format_rupiah(summary['total_allocated_rp']))}</div>
            <div class="cb-analytics-sub">{int(summary['goal_count'])} / {int(summary['max_goals'])} target tabungan aktif</div>
        </div>
        <div class="cb-analytics-card">
            <div class="cb-analytics-lbl">Saldo Bebas Tersedia</div>
            <div class="cb-analytics-val">{html.escape(format_rupiah(summary['available_unallocated_rp']))}</div>
            <div class="cb-analytics-sub">Siap dialokasikan ke target baru</div>
        </div>
    </div>
    """


def _render_goals_cards_html(summary: dict | None) -> str:
    if not isinstance(summary, dict) or not summary.get("allowed"):
        return ""
    goals = summary.get("goals") or []
    if not goals:
        return """
        <div class="cb-otp-empty">
            <strong>Belum Ada Target Tabungan</strong><br/>
            Buat target pertama Anda pada form <em>Buat Target Tabungan Baru</em> di bawah.
            Dana yang dialokasikan bersifat <em>earmark virtual</em> sehingga tidak mengubah saldo utama maupun rata-rata 30 hari.
        </div>
        """
    cards = []
    for g in goals:
        done = bool(g.get("completed"))
        card_cls = "cb-goal-card cb-goal-card-done" if done else "cb-goal-card"
        badge_cls = "cb-goal-badge cb-goal-badge-done" if done else "cb-goal-badge"
        badge_txt = "TERCAPAI" if done else f"{g['progress_pct']:g}%"
        dl_str = g.get("deadline") or ""
        if dl_str:
            dleft = g.get("days_left")
            dl_info = (
                f"Tenggat: {html.escape(dl_str)} ({dleft} hari lagi)"
                if (dleft is not None and dleft >= 0)
                else f"Tenggat: {html.escape(dl_str)} (lewat {abs(dleft)} hari)"
                if dleft is not None
                else f"Tenggat: {html.escape(dl_str)}"
            )
        else:
            dl_info = "Tanpa tenggat waktu"
        note_html = f"<br/><em>{html.escape(g['note'])}</em>" if g.get("note") else ""
        cards.append(
            f'<div class="{card_cls}">'
            f'<div class="cb-goal-head">'
            f'<span class="cb-goal-title">{html.escape(g["name"])}</span>'
            f'<span class="{badge_cls}">{badge_txt}</span>'
            f'</div>'
            f'<div class="cb-goal-meta"><strong>{html.escape(format_rupiah(g["allocated_rp"]))}</strong> / {html.escape(format_rupiah(g["target_rp"]))}</div>'
            f'<div class="cb-goal-progress-track"><div class="cb-goal-progress-fill" style="width:{g["progress_pct"]}%;"></div></div>'
            f'<div class="cb-goal-meta">Sisa: {html.escape(format_rupiah(g["remaining_rp"]))} &bull; {dl_info}{note_html}</div>'
            f'</div>'
        )
    return f'<div class="cb-goal-grid">{"".join(cards)}</div>'


def _goals_dropdown_choices(summary: dict | None) -> list:
    if not isinstance(summary, dict) or not summary.get("allowed"):
        return []
    return [
        (f"{g['name']} ({format_rupiah(g['allocated_rp'])} / {format_rupiah(g['target_rp'])})", g["goal_id"])
        for g in summary.get("goals", [])
    ]


def _render_statement_summary_html(stmt: dict | None) -> str:
    if not isinstance(stmt, dict) or not stmt.get("allowed"):
        return ""
    return f"""
    <div class="cb-stmt-card">
        <div class="cb-tier-head">
            <div>
                <strong style="font-size:1rem;">e-Statement Resmi &mdash; {html.escape(stmt['month_label'])}</strong>
                <div class="cb-tier-meta">{html.escape(stmt['display_name'])} ({html.escape(stmt['account_number'])}) &bull; Tier {html.escape(stmt['tier_label'])}</div>
            </div>
            <div class="cb-tier-meta">{int(stmt['transaction_count'])} transaksi</div>
        </div>
        <div class="cb-stmt-grid">
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Saldo Awal</div><div class="cb-analytics-val">{html.escape(format_rupiah(stmt['opening_balance_rp']))}</div></div>
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Total Uang Masuk</div><div class="cb-analytics-val cb-analytics-pos">+{html.escape(format_rupiah(stmt['total_inflow_rp']))}</div></div>
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Total Uang Keluar</div><div class="cb-analytics-val cb-analytics-neg">-{html.escape(format_rupiah(stmt['total_outflow_rp']))}</div></div>
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Saldo Akhir</div><div class="cb-analytics-val">{html.escape(format_rupiah(stmt['closing_balance_rp']))}</div></div>
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Total Pajak (Terpisah)</div><div class="cb-analytics-val">{html.escape(format_rupiah(stmt['total_tax_rp']))}</div><div class="cb-analytics-sub">Trf: {html.escape(format_rupiah(stmt['transfer_tax_rp']))} • Beli: {html.escape(format_rupiah(stmt['payment_tax_rp']))}</div></div>
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Total Biaya Admin</div><div class="cb-analytics-val">{html.escape(format_rupiah(stmt['total_admin_fee_rp']))}</div><div class="cb-analytics-sub">Terpisah dari pajak</div></div>
            <div class="cb-stmt-item"><div class="cb-analytics-lbl">Cashback Diterima</div><div class="cb-analytics-val cb-analytics-pos">+{html.escape(format_rupiah(stmt['total_cashback_rp']))}</div><div class="cb-analytics-sub">Bruto: {html.escape(format_rupiah(stmt['cashback_gross_rp']))}</div></div>
        </div>
    </div>
    """


def _format_statement_rows(stmt: dict | None) -> list:
    if not isinstance(stmt, dict) or not stmt.get("allowed"):
        return []
    rows = []
    for tx in stmt.get("transactions", []):
        amt = int(tx.get("amount_rp", 0))
        amt_str = f"+{format_rupiah(amt)}" if amt > 0 else format_rupiah(amt)
        rows.append([
            _format_time_short(tx.get("time", "")),
            str(tx.get("type", "")),
            str(tx.get("description", "")),
            amt_str,
            format_rupiah(tx.get("balance_after_rp", 0)),
        ])
    return rows


def _month_dropdown_choices(months: List[str], include_all: bool = False) -> list:
    choices = [(_format_month_label(mk), mk) for mk in months]
    if include_all:
        choices.append(("Semua Bulan", "ALL"))
    return choices


def _build_premium_tabs_tuple(session_token: str, snapshot: dict | None, is_customer: bool) -> tuple:
    """Bangun tepat 19 output untuk Tab 6 (Analitik), Tab 7 (Goals), dan Tab 8 (Monthly Statement)."""
    tier_info = (snapshot or {}).get("tier") if is_customer else None
    tier_id = str((tier_info or {}).get("tier_id", "regular")) if is_customer else "regular"

    # 1. Financial Analytics (5 outputs: 36..40)
    if is_customer and session_token and has_feature_access(tier_id, FEATURE_ANALYTICS):
        ok_a, _, rep_a = get_financial_analytics_report(session_token)
        if ok_a:
            m_choices = _month_dropdown_choices(rep_a["available_months"], include_all=True)
            a_tuple = (
                gr.update(visible=False, value=""),
                gr.update(visible=True),
                gr.update(choices=m_choices, value=rep_a["month_key"]),
                _render_analytics_html(rep_a),
                _format_analytics_table_rows(rep_a),
            )
        else:
            a_tuple = (
                gr.update(visible=True, value=_render_locked_feature_html(
                    "Financial Analytics",
                    "Pantau ringkasan arus kas bulanan, distribusi kategori transaksi, serta pemisahan tegas antara pajak dan biaya administrasi.",
                    ["Arus kas masuk vs keluar & tren 6 bulan", "Breakdown kategori transfer, pembelian, pajak, biaya admin & cashback", "Laporan audit-ready siap evaluasi"],
                    tier_info,
                )),
                gr.update(visible=False),
                gr.update(choices=[], value=None),
                "",
                [],
            )
    else:
        a_tuple = (
            gr.update(visible=bool(is_customer), value=_render_locked_feature_html(
                "Financial Analytics",
                "Pantau ringkasan arus kas bulanan, distribusi kategori transaksi, serta pemisahan tegas antara pajak dan biaya administrasi.",
                ["Arus kas masuk vs keluar & tren 6 bulan", "Breakdown kategori transfer, pembelian, pajak, biaya admin & cashback", "Laporan audit-ready siap evaluasi"],
                tier_info,
            ) if is_customer else ""),
            gr.update(visible=False),
            gr.update(choices=[], value=None),
            "",
            [],
        )

    # 2. Savings Goals (6 outputs: 41..46)
    if is_customer and session_token and has_feature_access(tier_id, FEATURE_GOALS):
        ok_g, _, sum_g = list_savings_goals(session_token)
        if ok_g:
            g_choices = _goals_dropdown_choices(sum_g)
            first_gid = g_choices[0][1] if g_choices else None
            g_tuple = (
                gr.update(visible=False, value=""),
                gr.update(visible=True),
                _render_goals_summary_html(sum_g),
                _render_goals_cards_html(sum_g),
                gr.update(choices=g_choices, value=first_gid),
                gr.update(choices=g_choices, value=first_gid),
            )
        else:
            g_tuple = (
                gr.update(visible=True, value=_render_locked_feature_html(
                    "Savings Goals (Target Tabungan)",
                    "Buat hingga 20 target tabungan dengan alokasi dana virtual (earmark) tanpa memotong saldo utama maupun rata-rata 30 hari Anda.",
                    ["Buat, edit, dan hapus target tabungan beserta tenggat waktu", "Alokasi & tarik earmark fleksibel kapan saja", "Saldo utama & perhitungan tier 30 hari tetap 100% utuh"],
                    tier_info,
                )),
                gr.update(visible=False),
                "",
                "",
                gr.update(choices=[], value=None),
                gr.update(choices=[], value=None),
            )
    else:
        g_tuple = (
            gr.update(visible=bool(is_customer), value=_render_locked_feature_html(
                "Savings Goals (Target Tabungan)",
                "Buat hingga 20 target tabungan dengan alokasi dana virtual (earmark) tanpa memotong saldo utama maupun rata-rata 30 hari Anda.",
                ["Buat, edit, dan hapus target tabungan beserta tenggat waktu", "Alokasi & tarik earmark fleksibel kapan saja", "Saldo utama & perhitungan tier 30 hari tetap 100% utuh"],
                tier_info,
            ) if is_customer else ""),
            gr.update(visible=False),
            "",
            "",
            gr.update(choices=[], value=None),
            gr.update(choices=[], value=None),
        )

    # 3. Monthly Statement (8 outputs: 47..54)
    if is_customer and session_token and has_feature_access(tier_id, FEATURE_STATEMENT):
        ok_s, _, html_p, csv_p, stmt = generate_monthly_statement_files(session_token)
        if ok_s:
            s_choices = _month_dropdown_choices(stmt["available_months"], include_all=False)
            s_tuple = (
                gr.update(visible=False, value=""),
                gr.update(visible=True),
                gr.update(choices=s_choices, value=stmt["month_key"]),
                _render_statement_summary_html(stmt),
                _format_statement_rows(stmt),
                gr.update(value=html_p, visible=bool(html_p)),
                gr.update(value=csv_p, visible=bool(csv_p)),
                "",
            )
        else:
            s_tuple = (
                gr.update(visible=True, value=_render_locked_feature_html(
                    "Monthly Statement (Laporan Bulanan)",
                    "Akses dan unduh laporan rekening bulanan resmi lengkap dengan saldo awal, arus masuk/keluar, pajak, biaya admin, cashback, dan saldo akhir.",
                    ["Rekonsiliasi saldo bulanan akurat & siap audit", "Ekspor e-Statement HTML siap cetak / Save-as-PDF", "Ekspor CSV UTF-8 BOM siap dibuka di Excel"],
                    tier_info,
                )),
                gr.update(visible=False),
                gr.update(choices=[], value=None),
                "",
                [],
                gr.update(value=None, visible=False),
                gr.update(value=None, visible=False),
                "",
            )
    else:
        s_tuple = (
            gr.update(visible=bool(is_customer), value=_render_locked_feature_html(
                "Monthly Statement (Laporan Bulanan)",
                "Akses dan unduh laporan rekening bulanan resmi lengkap dengan saldo awal, arus masuk/keluar, pajak, biaya admin, cashback, dan saldo akhir.",
                ["Rekonsiliasi saldo bulanan akurat & siap audit", "Ekspor e-Statement HTML siap cetak / Save-as-PDF", "Ekspor CSV UTF-8 BOM siap dibuka di Excel"],
                tier_info,
            ) if is_customer else ""),
            gr.update(visible=False),
            gr.update(choices=[], value=None),
            "",
            [],
            gr.update(value=None, visible=False),
            gr.update(value=None, visible=False),
            "",
        )

    return a_tuple + g_tuple + s_tuple


# ═══════════════════════════════════════════════════════════════
# HELPER RENDER TAHAP 4 (PRIORITY LOUNGE — 5 FITUR EKSKLUSIF)
# ═══════════════════════════════════════════════════════════════

def _render_priority_locked_html(tier_info: dict | None = None) -> str:
    tcfg = get_tier_config()
    prio_min = int((tier_info or {}).get("priority_min_balance_rp", tcfg.get("priority_min_balance_rp", 75_000_000)))
    cur_label = html.escape(str((tier_info or {}).get("tier_label", "Regular")))
    avg_bal = int((tier_info or {}).get("avg_balance_30d_rp", 0))
    need_rp = max(0, (prio_min + 1) - avg_bal)
    return f"""
    <div class="cb-locked-card cb-locked-card-priority">
        <span class="cb-locked-badge">Eksklusif Tier Priority</span>
        <h3 class="cb-locked-title">Celeste Priority Lounge</h3>
        <p class="cb-locked-desc">
            Akses 5 layanan perbankan privat khusus nasabah dengan Total Aset (AUM) rata-rata 30 hari di atas <strong>{html.escape(format_rupiah(prio_min))}</strong>.
        </p>
        <div class="cb-locked-list">
            <span>&#10022; Wealth Dashboard &mdash; total AUM, alokasi aset &amp; pertumbuhan kekayaan</span>
            <span>&#10022; Multi-Currency Wallet &mdash; dompet virtual USD, SGD, EUR &amp; JPY</span>
            <span>&#10022; Investment Simulator &mdash; RDPU, Obligasi SBN, Saham &amp; Emas simulasi</span>
            <span>&#10022; Personal Banking Advisor &mdash; rekomendasi finansial rule-based otomatis</span>
            <span>&#10022; Advanced Financial Reports &mdash; periode kustom &amp; efisiensi benefit</span>
        </div>
        <div class="cb-locked-note">
            Tier Anda saat ini: <strong>{cur_label}</strong> &bull;
            Butuh <strong>+{html.escape(format_rupiah(need_rp))}</strong> lagi menuju <strong>Tier Priority</strong> (Infinite Debit).
        </div>
    </div>
    """


def _render_wealth_html(rep: dict | None) -> str:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return ""
    g_delta = int(rep.get("growth_delta_rp", 0))
    g_pct = float(rep.get("growth_pct", 0.0))
    g_cls = "cb-pl-pos" if g_delta >= 0 else "cb-pl-neg"
    g_sign = "+" if g_delta > 0 else ""
    d_pl = int(rep.get("invest_daily_pl_rp", 0))
    d_cls = "cb-pl-pos" if d_pl >= 0 else "cb-pl-neg"
    d_str = f"+{format_rupiah(d_pl)}" if d_pl > 0 else format_rupiah(d_pl)

    alloc_bars = "".join(
        f'<div class="cb-bar-row">'
        f'<div class="cb-bar-meta"><span>{html.escape(a["label"])}</span>'
        f'<strong>{html.escape(format_rupiah(a["amount_rp"]))} ({a["pct"]:g}%)</strong></div>'
        f'<div class="cb-bar-track"><div class="cb-bar-fill cb-bar-{html.escape(a["color"])}" style="width:{a["pct"]}%;"></div></div>'
        f'</div>'
        for a in rep.get("allocations", [])
    )

    series = rep.get("growth_series", [])
    s_max = max([1] + [int(x["wealth_rp"]) for x in series])
    growth_bars = "".join(
        f'<div class="cb-bar-row">'
        f'<div class="cb-bar-meta"><span>{html.escape(x["date"])}</span><strong>{html.escape(format_rupiah(x["wealth_rp"]))}</strong></div>'
        f'<div class="cb-bar-track"><div class="cb-bar-fill cb-bar-tax" style="width:{round((int(x["wealth_rp"]) / s_max) * 100.0, 1)}%;"></div></div>'
        f'</div>'
        for x in series
    ) or '<div class="cb-tier-meta">Snapshot kekayaan harian sedang dikumpulkan.</div>'

    return f"""
    <div class="cb-wealth-hero">
        <div class="cb-wealth-lbl">Total Aset Virtual (AUM &bull; Tanpa Double-Counting)</div>
        <div class="cb-wealth-val">{html.escape(format_rupiah(rep['total_wealth_rp']))}</div>
        <div class="cb-wealth-sub">
            Pertumbuhan Periode Snapshot: <strong class="{g_cls}">{g_sign}{html.escape(format_rupiah(g_delta))} ({g_sign}{g_pct:g}%)</strong>
            &bull; P/L Harian Investasi: <strong class="{d_cls}">{html.escape(d_str)}</strong>
        </div>
    </div>
    <div class="cb-analytics-grid">
        <div class="cb-analytics-card"><div class="cb-analytics-lbl">Kas IDR Bebas</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep['free_idr_rp']))}</div><div class="cb-analytics-sub">Siap transaksi / investasi</div></div>
        <div class="cb-analytics-card"><div class="cb-analytics-lbl">Savings Goals (Earmark)</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep['goals_earmark_rp']))}</div><div class="cb-analytics-sub">Di dalam saldo IDR utama</div></div>
        <div class="cb-analytics-card"><div class="cb-analytics-lbl">Dompet FX (eq. IDR)</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep['fx_value_idr']))}</div><div class="cb-analytics-sub">USD, SGD, EUR &amp; JPY</div></div>
        <div class="cb-analytics-card"><div class="cb-analytics-lbl">Portofolio Investasi</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep['invest_value_idr']))}</div><div class="cb-analytics-sub">Nilai pasar terkini</div></div>
    </div>
    <div class="cb-chart-grid">
        <div class="cb-chart-box"><div class="cb-chart-title">Persentase Alokasi Aset</div>{alloc_bars}</div>
        <div class="cb-chart-box"><div class="cb-chart-title">Pertumbuhan Kekayaan (Snapshot Harian)</div>{growth_bars}</div>
    </div>
    """


def _render_fx_wallets_html(rep: dict | None) -> str:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return ""
    cards = "".join(
        f'<div class="cb-fx-card">'
        f'<div class="cb-fx-code">{html.escape(w["code"])} &mdash; {html.escape(w["name"])}</div>'
        f'<div class="cb-fx-bal">{html.escape(w["balance_formatted"])}</div>'
        f'<div class="cb-fx-meta">Nilai eq.: <strong>{html.escape(format_rupiah(w["value_idr"]))}</strong></div>'
        f'<div class="cb-fx-meta">Kurs referensi: {html.escape(format_rupiah(w["rate_idr"]))} / {html.escape(w["code"])}</div>'
        f'</div>'
        for w in rep.get("wallets", [])
    )
    spread_pct = float(rep.get("spread_pct", DEFAULT_FX_SPREAD_PCT))
    return (
        f'<div class="cb-analytics-grid">'
        f'<div class="cb-analytics-card"><div class="cb-analytics-lbl">Saldo IDR Utama</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep.get("balance_idr", 0)))}</div></div>'
        f'<div class="cb-analytics-card"><div class="cb-analytics-lbl">Total Dompet Valas (eq. IDR)</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep.get("total_fx_idr", 0)))}</div></div>'
        f'</div>'
        f'<div class="cb-tier-meta" style="margin:6px 0 10px;">Spread beli/jual FX aktif: <strong>{spread_pct:g}%</strong> (masuk Kas Bank) &bull; Pencairan Valas &rarr; IDR bergantung pada ketersediaan Kas Bank.</div>'
        f'<div class="cb-fx-grid">{cards}</div>'
    )


def _format_fx_tx_rows(rep: dict | None) -> list:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return []
    return [
        [_format_time_short(t.get("time", "")), str(t.get("id", "")), str(t.get("direction", "")), format_rupiah(t.get("rate_idr", 0)), format_rupiah(t.get("idr_amount", 0)), str(t.get("fx_formatted", ""))]
        for t in rep.get("transactions", [])
    ]


def _render_inv_summary_html(rep: dict | None) -> str:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return ""
    d_pl = int(rep.get("total_daily_pl_rp", 0))
    u_pl = int(rep.get("total_unrealized_pl_rp", 0))
    r_pl = int(rep.get("realized_pl_rp", 0))
    def _pl_fmt(v: int) -> tuple[str, str]:
        return ("cb-pl-pos" if v >= 0 else "cb-pl-neg"), (f"+{format_rupiah(v)}" if v > 0 else format_rupiah(v))
    d_cls, d_txt = _pl_fmt(d_pl)
    u_cls, u_txt = _pl_fmt(u_pl)
    r_cls, r_txt = _pl_fmt(r_pl)

    cards = []
    for ins in rep.get("instruments", []):
        c_cls = "cb-pl-pos" if ins["daily_change_pct"] >= 0 else "cb-pl-neg"
        c_sign = "+" if ins["daily_change_pct"] > 0 else ""
        cards.append(
            f'<div class="cb-inv-card">'
            f'<div class="cb-fx-code">{html.escape(ins["code"])} &bull; {html.escape(ins["type"])} ({html.escape(ins["risk"])})</div>'
            f'<div class="cb-fx-bal">{html.escape(format_rupiah(int(round(ins["nav_rp"]))))} <span class="{c_cls}" style="font-size:0.8rem;">{c_sign}{ins["daily_change_pct"]:g}%</span></div>'
            f'<div class="cb-fx-meta">{html.escape(ins["name"])}</div>'
            f'<div class="cb-fx-meta">Unit: <strong>{ins["units"]:.4f}</strong> &bull; Nilai: <strong>{html.escape(format_rupiah(ins["market_value_rp"]))}</strong></div>'
            f'</div>'
        )

    fee_pct = float(rep.get("fee_pct", DEFAULT_INVEST_FEE_PCT))
    return (
        f'<div class="cb-analytics-grid">'
        f'<div class="cb-analytics-card"><div class="cb-analytics-lbl">Nilai Pasar Portofolio</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep["total_market_value_rp"]))}</div><div class="cb-analytics-sub">Tanggal referensi pasar: {html.escape(rep["effective_date"])}</div></div>'
        f'<div class="cb-analytics-card"><div class="cb-analytics-lbl">Estimasi P/L Harian</div><div class="cb-analytics-val {d_cls}">{html.escape(d_txt)}</div><div class="cb-analytics-sub">Perubahan dibanding hari pasar sebelumnya</div></div>'
        f'<div class="cb-analytics-card"><div class="cb-analytics-lbl">Unrealized P/L</div><div class="cb-analytics-val {u_cls}">{html.escape(u_txt)}</div><div class="cb-analytics-sub">Modal: {html.escape(format_rupiah(rep["total_cost_rp"]))}</div></div>'
        f'<div class="cb-analytics-card"><div class="cb-analytics-lbl">Realized P/L</div><div class="cb-analytics-val {r_cls}">{html.escape(r_txt)}</div><div class="cb-analytics-sub">Dari penjualan sebelumnya</div></div>'
        f'</div>'
        f'<div class="cb-tier-meta" style="margin:6px 0 10px;">Biaya transaksi beli &amp; jual: <strong>{fee_pct:g}%</strong> (masuk Kas Bank) &bull; Pencairan jual unit bergantung pada ketersediaan Kas Bank.</div>'
        f'<div class="cb-inv-grid">{"".join(cards)}</div>'
    )


def _format_inv_holdings_rows(rep: dict | None) -> list:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return []
    rows = []
    for ins in rep.get("instruments", []):
        u_pl = int(ins["unrealized_pl_rp"])
        u_str = f"+{format_rupiah(u_pl)}" if u_pl > 0 else format_rupiah(u_pl)
        d_pl = int(ins["daily_pl_rp"])
        d_str = f"+{format_rupiah(d_pl)}" if d_pl > 0 else format_rupiah(d_pl)
        rows.append([
            ins["code"],
            ins["name"],
            f"{ins['units']:.4f}",
            format_rupiah(int(round(ins["avg_cost_rp"]))),
            format_rupiah(int(round(ins["nav_rp"]))),
            format_rupiah(ins["market_value_rp"]),
            d_str,
            f"{u_str} ({ins['unrealized_pl_pct']:g}%)",
        ])
    return rows


def _format_inv_tx_rows(rep: dict | None) -> list:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return []
    rows = []
    for t in rep.get("transactions", []):
        r_pl = int(t.get("realized_pl_rp", 0))
        r_str = (f"+{format_rupiah(r_pl)}" if r_pl > 0 else format_rupiah(r_pl)) if t.get("action") == "SELL" else "-"
        rows.append([
            _format_time_short(t.get("time", "")),
            str(t.get("action", "")),
            str(t.get("code", "")),
            f"{float(t.get('units', 0)):.4f}",
            format_rupiah(int(round(float(t.get("nav_rp", 0))))),
            format_rupiah(int(t.get("amount_rp", 0))),
            r_str,
        ])
    return rows


def _render_advisor_html(rep: dict | None) -> str:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return ""
    score = int(rep.get("health_score", 0))
    grade = html.escape(str(rep.get("health_grade", "Baik")))
    items_html = []
    for r in rep.get("recommendations", []):
        pr = str(r.get("priority", "SARAN")).upper()
        cls = "cb-adv-high" if pr == "PENTING" else ("cb-adv-opt" if pr == "OPTIMAL" else "cb-adv-mid")
        items_html.append(
            f'<div class="cb-advisor-item {cls}">'
            f'<div class="cb-adv-head"><strong>{html.escape(r["title"])}</strong>'
            f'<span class="cb-adv-tag">{html.escape(r["category"])} &bull; {html.escape(pr)}</span></div>'
            f'<div class="cb-tier-meta">{html.escape(r["detail"])}</div>'
            f'<div class="cb-tier-meta" style="margin-top:3px;"><strong>Saran:</strong> {html.escape(r["action_hint"])}</div>'
            f'</div>'
        )
    return (
        f'<div class="cb-advisor-score">'
        f'<div><div class="cb-analytics-lbl">Skor Kesehatan Finansial (Rule-Based)</div>'
        f'<div style="font-size:1.85rem;font-weight:900;">{score} / 100 <span style="font-size:0.95rem;opacity:0.8;">({grade})</span></div></div>'
        f'<div class="cb-tier-meta">AUM: <strong>{html.escape(format_rupiah(rep["aum_rp"]))}</strong> &bull; '
        f'Rasio Tabungan 30h: <strong>{rep["savings_rate_30d_pct"]:g}%</strong></div>'
        f'</div><div class="cb-advisor-list">{"".join(items_html)}</div>'
    )


def _render_adv_summary_html(rep: dict | None) -> str:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return ""
    eff = int(rep.get("net_benefit_vs_charges_rp", 0))
    eff_cls = "cb-pl-pos" if eff >= 0 else "cb-pl-neg"
    eff_str = f"+{format_rupiah(eff)}" if eff > 0 else format_rupiah(eff)
    return f"""
    <div class="cb-adv-box">
        <div class="cb-tier-head">
            <strong style="font-size:1rem;">Advanced Financial Report &mdash; {html.escape(rep['start_date'])} s/d {html.escape(rep['end_date'])}</strong>
            <span class="cb-tier-meta">{int(rep['tx_count'])} transaksi IDR</span>
        </div>
        <div class="cb-analytics-grid">
            <div class="cb-analytics-card"><div class="cb-analytics-lbl">Total AUM</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep['total_wealth_rp']))}</div><div class="cb-analytics-sub">FX: {html.escape(format_rupiah(rep['fx_total_idr']))} • Inv: {html.escape(format_rupiah(rep['invest_market_value_rp']))}</div></div>
            <div class="cb-analytics-card"><div class="cb-analytics-lbl">Arus Kas Periode</div><div class="cb-analytics-val">{html.escape(format_rupiah(rep['net_cashflow_rp']))}</div><div class="cb-analytics-sub">+{html.escape(format_rupiah(rep['total_inflow_rp']))} / -{html.escape(format_rupiah(rep['total_outflow_rp']))}</div></div>
            <div class="cb-analytics-card"><div class="cb-analytics-lbl">Total Benefit Tier</div><div class="cb-analytics-val cb-pl-pos">+{html.escape(format_rupiah(rep['total_tier_benefit_rp']))}</div><div class="cb-analytics-sub">Cashback: {html.escape(format_rupiah(rep['cashback_net_rp']))} • Hemat Admin: {html.escape(format_rupiah(rep['estimated_fee_saved_rp']))} ({int(rep['free_transfers_used_period'])} tx)</div></div>
            <div class="cb-analytics-card"><div class="cb-analytics-lbl">Efisiensi vs Pajak/Biaya</div><div class="cb-analytics-val {eff_cls}">{html.escape(eff_str)}</div><div class="cb-analytics-sub">Pajak: {html.escape(format_rupiah(rep['total_tax_rp']))} • Admin Dibayar: {html.escape(format_rupiah(rep['total_admin_fee_rp']))}</div></div>
        </div>
    </div>
    """


def _format_adv_table_rows(rep: dict | None) -> list:
    if not isinstance(rep, dict) or not rep.get("allowed"):
        return []
    return [
        ["Arus Kas", "Pemasukan Periode", format_rupiah(rep["total_inflow_rp"]), f"{rep['start_date']} s/d {rep['end_date']}"],
        ["Arus Kas", "Pengeluaran Periode", format_rupiah(rep["total_outflow_rp"]), f"{rep['tx_count']} transaksi"],
        ["Benefit", "Cashback Bersih Diterima", format_rupiah(rep["cashback_net_rp"]), f"Tier Priority {float(rep.get('cashback_rate_pct', 2.0)):g}%"],
        ["Benefit", "Penghematan Biaya Admin Transfer", format_rupiah(rep["estimated_fee_saved_rp"]), f"{rep['free_transfers_used_period']} transfer gratis"],
        ["Beban", "Pajak Transfer + Pembelian (Terpisah)", format_rupiah(rep["total_tax_rp"]), f"Trf {format_rupiah(rep['transfer_tax_rp'])} | Beli {format_rupiah(rep['payment_tax_rp'])}"],
        ["Beban", "Biaya Admin Transfer Dibayar", format_rupiah(rep["total_admin_fee_rp"]), "Di luar kuota gratis"],
        ["Portofolio", "Dompet Multi-Mata Uang (eq. IDR)", format_rupiah(rep["fx_total_idr"]), "USD/SGD/EUR/JPY"],
        ["Portofolio", "Investasi (Nilai Pasar)", format_rupiah(rep["invest_market_value_rp"]), f"Modal {format_rupiah(rep['invest_cost_basis_rp'])}"],
        ["Portofolio", "Unrealized / Realized P/L", f"{format_rupiah(rep['invest_unrealized_pl_rp'])} / {format_rupiah(rep['invest_realized_pl_rp'])}", f"Daily P/L {format_rupiah(rep['invest_daily_pl_rp'])}"],
    ]


def _build_priority_tab_tuple(session_token: str, snapshot: dict | None, is_customer: bool) -> tuple:
    """Bangun tepat 16 output untuk Tab 9 Priority Lounge (indices 55..70)."""
    tier_info = (snapshot or {}).get("tier") if is_customer else None
    tier_id = str((tier_info or {}).get("tier_id", "regular")) if is_customer else "regular"
    from datetime import date as _d
    def_start = _d.today().replace(day=1).isoformat()
    def_end = _d.today().isoformat()

    if is_customer and session_token and has_feature_access(tier_id, FEATURE_WEALTH):
        ok_w, _, w_rep = get_wealth_dashboard_report(session_token)
        ok_f, _, fx_rep = get_fx_wallet_report(session_token)
        ok_i, _, inv_rep = get_investment_portfolio_report(session_token)
        ok_ad, _, ad_rep = get_personal_advisor_report(session_token)
        ok_ar, _, hp, cp, ar_rep = generate_advanced_report_files(session_token, def_start, def_end)
        return (
            gr.update(visible=False, value=""),
            gr.update(visible=True),
            _render_wealth_html(w_rep if ok_w else None),
            _render_fx_wallets_html(fx_rep if ok_f else None),
            _format_fx_tx_rows(fx_rep if ok_f else None),
            _render_inv_summary_html(inv_rep if ok_i else None),
            _format_inv_holdings_rows(inv_rep if ok_i else None),
            _format_inv_tx_rows(inv_rep if ok_i else None),
            _render_advisor_html(ad_rep if ok_ad else None),
            def_start,
            def_end,
            _render_adv_summary_html(ar_rep if ok_ar else None),
            _format_adv_table_rows(ar_rep if ok_ar else None),
            gr.update(value=hp if ok_ar else None, visible=bool(ok_ar and hp)),
            gr.update(value=cp if ok_ar else None, visible=bool(ok_ar and cp)),
            "",
        )

    return (
        gr.update(visible=bool(is_customer), value=_render_priority_locked_html(tier_info) if is_customer else ""),
        gr.update(visible=False),
        "",
        "",
        [],
        "",
        [],
        [],
        "",
        def_start,
        def_end,
        "",
        [],
        gr.update(value=None, visible=False),
        gr.update(value=None, visible=False),
        "",
    )


AUTH_OUTPUT_COUNT = 71


def _build_dashboard_tuple(vault_id: str, session_token: str) -> tuple:
    user = require_bank_session(session_token)
    is_bank_admin = (user.get("role") == "bank_admin")
    switcher_upd, logout_all_upd = _build_bank_switcher_updates(vault_id, user["username"])
    settings = get_bank_settings()

    if is_bank_admin:
        header_md = f"**{user['username']}** &bull; Role: `ADMIN BANK` &bull; Otoritas & Kas Bank"
        admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, sub_tax, trf_fee, trf_tax, allow_reg = _build_authority_view(session_token)
        cust_stats = ""
        card_html = ""
        card_info_md = ""
        recent_rows = []
        otp_html = ""
        mut_rows = []
        toggle_btn = gr.update(visible=False, value="Perlihatkan Nomor & CVV")
        tier_info = None
        trf_preview_html = ""
        snapshot = None
    else:
        snapshot = get_bank_snapshot(user["username"], is_token=False)
        settings = snapshot.get("settings", settings)
        tier_info = snapshot.get("tier")
        header_md = (
            f"**{user['username']}** &bull; Rekening: `{user['account_number']}` &bull; Role: `NASABAH`"
        )
        cust_stats = _render_stats_html(snapshot)
        card_html = _render_debit_card_html(snapshot)
        card_info_md = _render_card_info_md(snapshot)
        recent_rows = _format_mutations(snapshot["mutations"], limit=5)
        otp_html = _render_otp_inbox_html(snapshot["otp_inbox"])
        mut_rows = _format_mutations(snapshot["mutations"])
        toggle_btn = _card_toggle_btn_update(snapshot, False)
        trf_preview_html = _render_transfer_preview_html(_preview_quote_from_snapshot(snapshot, 10_000))
        admin_stats_html = ""
        acc_rows, target_dd, treasury_md, treasury_rows = [], gr.update(choices=[], value=None), "", []
        sub_tax = float(settings.get("subscription_tax_pct", 11.0))
        trf_fee = int(settings.get("transfer_fee_rp", 2500))
        trf_tax = float(settings.get("transfer_tax_pct", 0.0))
        allow_reg = bool(settings.get("allow_bank_registration", True))

    premium_tabs = _build_premium_tabs_tuple(session_token, snapshot, is_customer=(not is_bank_admin))
    priority_tabs = _build_priority_tab_tuple(session_token, snapshot, is_customer=(not is_bank_admin))

    return (
        session_token,                                      # 0  bank_session_state
        gr.update(visible=False),                           # 1  bank_auth_view
        gr.update(visible=True),                            # 2  bank_app_view
        header_md,                                          # 3  bank_header_md
        gr.update(visible=not is_bank_admin),               # 4  bank_customer_view
        gr.update(visible=is_bank_admin),                   # 5  bank_admin_view
        cust_stats,                                         # 6  bank_stats_html
        admin_stats_html,                                   # 7  bank_admin_stats_html
        card_html,                                          # 8  bank_card_html
        card_info_md,                                       # 9  bank_card_info_md
        recent_rows,                                        # 10 bank_recent_table
        otp_html,                                           # 11 bank_otp_html
        mut_rows,                                           # 12 bank_mutations_table
        "",                                                 # 13 bank_card_status
        "",                                                 # 14 bank_deposit_status
        "",                                                 # 15 bank_otp_status
        "",                                                 # 16 bank_transfer_status
        _render_transfer_policy_md(settings, tier_info),    # 17 bank_transfer_policy_md
        vault_id,                                           # 18 bank_vault_id_state
        switcher_upd,                                       # 19 bank_account_switcher_dd
        logout_all_upd,                                     # 20 bank_logout_all_btn
        gr.update(visible=False),                           # 21 bank_add_account_panel
        False,                                              # 22 bank_add_acc_open_state
        user["username"],                                   # 23 bank_tab_user_box
        False,                                              # 24 bank_card_revealed_state
        toggle_btn,                                         # 25 bank_toggle_card_btn
        acc_rows,                                           # 26 auth_accounts_table
        target_dd,                                          # 27 auth_target_dd
        treasury_md,                                        # 28 auth_treasury_md
        treasury_rows,                                      # 29 auth_treasury_table
        sub_tax,                                            # 30 auth_sub_tax_input
        trf_fee,                                            # 31 auth_trf_fee_input
        trf_tax,                                            # 32 auth_trf_tax_input
        allow_reg,                                          # 33 auth_allow_reg_cb
        "",                                                 # 34 auth_status_md
        trf_preview_html,                                   # 35 bank_transfer_preview_html
        *premium_tabs,                                      # 36..54 Phase 3 tabs
        *priority_tabs,                                     # 55..70 Phase 4 Priority Lounge
    )


def _build_logout_tuple(vault_id: str = "") -> tuple:
    settings = get_bank_settings()
    empty_premium = _build_premium_tabs_tuple("", None, is_customer=False)
    empty_priority = _build_priority_tab_tuple("", None, is_customer=False)
    return (
        "",
        gr.update(visible=True),
        gr.update(visible=False),
        "",
        gr.update(visible=False),
        gr.update(visible=False),
        "",
        "",
        "",
        "",
        [],
        "",
        [],
        "",
        "",
        "",
        "",
        _render_transfer_policy_md(settings),
        vault_id,
        gr.update(choices=[], value=None),
        gr.update(visible=False),
        gr.update(visible=False),
        False,
        "",
        False,
        gr.update(visible=False, value="Perlihatkan Nomor & CVV"),
        [],
        gr.update(choices=[], value=None),
        "",
        [],
        float(settings.get("subscription_tax_pct", 11.0)),
        int(settings.get("transfer_fee_rp", 2500)),
        float(settings.get("transfer_tax_pct", 0.0)),
        bool(settings.get("allow_bank_registration", True)),
        "",
        _render_transfer_preview_html(None),
        *empty_premium,
        *empty_priority,
    )


def _no_change_auth() -> tuple:
    return (gr.update(),) * AUTH_OUTPUT_COUNT


# ═══════════════════════════════════════════════════════════════
# EVENT HANDLERS
# ═══════════════════════════════════════════════════════════════

def handle_bank_setup(vault_id: str, username: str, display_name: str, password: str, confirm_pw: str):
    ok, msg, token = setup_first_bank_admin(username, password, confirm_pw, display_name=display_name)
    if not ok:
        return _no_change_auth() + (f"**Gagal:** {msg}", "", "")
    try:
        new_vid = attach_bank_session_to_vault(vault_id, token)
        return _build_dashboard_tuple(new_vid, token) + ("", "", "")
    except Exception:
        _logger.exception("Gagal membuka tampilan Admin Bank")
        logout_bank_user(token)
        return _no_change_auth() + ("**Gagal memuat Admin Bank.** Silakan coba lagi.", "", "")


def handle_bank_login(vault_id: str, username: str, password: str):
    ok, msg, token = login_bank_user(username, password)
    if not ok:
        gr.Warning(msg)
        return _no_change_auth() + (format_status_html(f"**Gagal:** {msg}"), "")
    try:
        new_vid = attach_bank_session_to_vault(vault_id, token)
        return _build_dashboard_tuple(new_vid, token) + ("", "")
    except Exception:
        _logger.exception("Gagal membuka tampilan setelah login bank")
        logout_bank_user(token)
        gr.Warning("Gagal memuat Celeste Bank. Silakan coba lagi.")
        return _no_change_auth() + (format_status_html("**Gagal memuat Celeste Bank.** Silakan coba lagi."), "")


def handle_bank_register(vault_id: str, username: str, display_name: str, password: str, confirm_pw: str):
    ok, msg, token = register_bank_customer(username, password, confirm_pw, display_name=display_name)
    if not ok:
        gr.Warning(msg)
        return _no_change_auth() + (format_status_html(f"**Gagal:** {msg}"), "", "")
    try:
        new_vid = attach_bank_session_to_vault(vault_id, token)
        gr.Info("Rekening Celeste Bank berhasil dibuka.")
        return _build_dashboard_tuple(new_vid, token) + ("", "", "")
    except Exception:
        _logger.exception("Gagal membuka tampilan rekening baru")
        logout_bank_user(token)
        gr.Warning("Gagal membuka rekening. Silakan coba lagi.")
        return _no_change_auth() + (format_status_html("**Gagal membuka rekening.** Silakan coba lagi."), "", "")


def _format_bank_add_reg_info_md(session_token: str) -> str:
    settings = get_bank_settings()
    allow_reg = bool(settings.get("allow_bank_registration", True))
    actor = get_bank_session_user(session_token)
    if allow_reg:
        return (
            "Pendaftaran nasabah baru **terbuka**. Rekening baru (`8801-XXXX-XXXX`) "
            "otomatis ditambahkan ke dropdown **Akun Aktif** tanpa keluar dari sesi saat ini."
        )
    if actor and actor.get("role") == "bank_admin":
        return (
            "Pendaftaran publik sedang **ditutup**, namun sebagai **Admin Bank** "
            "Anda tetap dapat membuka rekening nasabah baru secara privat."
        )
    return "Pendaftaran nasabah baru sedang **ditutup** oleh Admin Celeste Bank."


def handle_bank_toggle_add_acc(vault_id: str, session_token: str, is_open: bool):
    next_open = not bool(is_open)
    active_user = get_bank_session_user(session_token)
    active_uname = active_user["username"] if active_user else ""
    switcher_upd, logout_all_upd = _build_bank_switcher_updates(vault_id, active_uname)
    return (
        gr.update(visible=next_open),
        next_open,
        switcher_upd,
        logout_all_upd,
        "",
        "",
        _format_bank_add_reg_info_md(session_token),
        "",
        "",
        "",
    )


def handle_bank_register_in_app(
    vault_id: str,
    current_token: str,
    username: str,
    display_name: str,
    password: str,
    confirm_pw: str,
    switch_immediately: bool,
):
    ok, msg, new_token = register_bank_customer(
        username, password, confirm_pw,
        display_name=display_name,
        actor_session_token=current_token,
    )
    if not ok:
        return _no_change_auth() + (f"**Gagal:** {msg}", gr.update(), gr.update(), "", "")
    try:
        if bool(switch_immediately):
            new_vid = attach_bank_session_to_vault(vault_id, new_token, set_active=True)
            return _build_dashboard_tuple(new_vid, new_token) + ("", "", "", "", "")

        new_vid = attach_bank_session_to_vault(vault_id, new_token, set_active=False)
        cur_user = get_bank_session_user(current_token)
        active_uname = cur_user["username"] if cur_user else ""
        switcher_upd, logout_all_upd = _build_bank_switcher_updates(new_vid, active_uname)
        res = list(_no_change_auth())
        res[18] = new_vid
        res[19] = switcher_upd
        res[20] = logout_all_upd
        if cur_user and cur_user.get("role") == "bank_admin":
            admin_stats_html, acc_rows, target_dd, *_ = _build_authority_view(current_token)
            res[7] = admin_stats_html
            res[26] = acc_rows
            res[27] = target_dd
        return tuple(res) + (
            f"**Berhasil:** {msg} Rekening baru sudah masuk ke dropdown **Akun Aktif**.",
            "",
            "",
            "",
            "",
        )
    except Exception:
        _logger.exception("Gagal menampilkan rekening tambahan")
        logout_bank_user(new_token)
        return _no_change_auth() + ("**Gagal membuka rekening.** Silakan coba lagi.", gr.update(), gr.update(), "", "")


def handle_bank_add_account(vault_id: str, username: str, password: str):
    ok, msg, token = login_bank_user(username, password)
    if not ok:
        return _no_change_auth() + (f"**Gagal:** {msg}", gr.update(), "")
    try:
        new_vid = attach_bank_session_to_vault(vault_id, token)
        return _build_dashboard_tuple(new_vid, token) + ("", "", "")
    except Exception:
        _logger.exception("Gagal memuat akun bank tambahan")
        logout_bank_user(token)
        return _no_change_auth() + ("**Gagal memuat akun.** Silakan coba lagi.", gr.update(), "")


def handle_bank_switch_account(vault_id: str, current_token: str, target_username: str):
    target_token, _ = switch_bank_vault_account(vault_id, target_username)
    if target_token:
        try:
            return _build_dashboard_tuple(vault_id, target_token)
        except Exception:
            _logger.exception("Gagal beralih akun bank")

    cur_user = get_bank_session_user(current_token)
    if cur_user:
        switcher_upd, logout_all_upd = _build_bank_switcher_updates(vault_id, cur_user["username"])
        res = list(_no_change_auth())
        res[19] = switcher_upd
        res[20] = logout_all_upd
        return tuple(res)
    return _build_logout_tuple("")


def handle_bank_logout(vault_id: str, session_token: str):
    next_token, _ = logout_bank_vault_account(vault_id, session_token)
    if next_token:
        try:
            return _build_dashboard_tuple(vault_id, next_token) + ("", "")
        except Exception:
            _logger.exception("Gagal membuka sesi bank berikutnya saat logout")
    return _build_logout_tuple("") + (render_status_html("info", "Anda telah keluar dari sesi Celeste Bank."), "")


def handle_bank_logout_all(vault_id: str, session_token: str):
    logout_all_bank_vault_accounts(vault_id, current_token=session_token)
    return _build_logout_tuple("") + (render_status_html("info", "Seluruh sesi akun bank telah dikeluarkan dari browser ini."), "")


def handle_bank_boot(vault_id: str, preferred_username: str = ""):
    setup_upd, login_reg_upd, reg_note = _auth_mode_updates()
    vid, token, _ = resolve_bank_vault_boot(vault_id, preferred_username=preferred_username)
    if token:
        try:
            return _build_dashboard_tuple(vid, token) + (setup_upd, login_reg_upd, reg_note, "", "")
        except Exception:
            _logger.exception("Gagal memulihkan sesi saat memuat portal bank")
    return _build_logout_tuple("") + (setup_upd, login_reg_upd, reg_note, "", "")


def handle_refresh_all(vault_id: str, session_token: str, transfer_amount_raw=10_000):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return (gr.update(),) * (23 + 19 + 16)
    gr.Info("Data rekening berhasil disinkronkan.")
    user = res_s
    switcher_upd, logout_all_upd = _build_bank_switcher_updates(vault_id, user["username"])
    is_bank_admin = (user.get("role") == "bank_admin")
    settings = get_bank_settings()

    if is_bank_admin:
        admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, sub_tax, trf_fee, trf_tax, allow_reg = _build_authority_view(session_token)
        cust_stats = ""
        card_html = ""
        card_info_md = ""
        recent_rows = []
        otp_html = ""
        mut_rows = []
        toggle_btn = gr.update(visible=False, value="Perlihatkan Nomor & CVV")
        tier_info = None
        trf_preview_html = ""
        snapshot = None
    else:
        snapshot = get_bank_snapshot(user["username"], is_token=False)
        settings = snapshot.get("settings", settings)
        tier_info = snapshot.get("tier")
        cust_stats = _render_stats_html(snapshot)
        card_html = _render_debit_card_html(snapshot, None)
        card_info_md = _render_card_info_md(snapshot)
        recent_rows = _format_mutations(snapshot["mutations"], limit=5)
        otp_html = _render_otp_inbox_html(snapshot["otp_inbox"])
        mut_rows = _format_mutations(snapshot["mutations"])
        toggle_btn = _card_toggle_btn_update(snapshot, False)
        trf_preview_html = _render_transfer_preview_html(_preview_quote_from_snapshot(snapshot, transfer_amount_raw))
        admin_stats_html = ""
        acc_rows, target_dd, treasury_md, treasury_rows = [], gr.update(choices=[], value=None), "", []
        sub_tax = float(settings.get("subscription_tax_pct", 11.0))
        trf_fee = int(settings.get("transfer_fee_rp", 2500))
        trf_tax = float(settings.get("transfer_tax_pct", 0.0))
        allow_reg = bool(settings.get("allow_bank_registration", True))

    premium_tabs = _build_premium_tabs_tuple(session_token, snapshot, is_customer=(not is_bank_admin))
    priority_tabs = _build_priority_tab_tuple(session_token, snapshot, is_customer=(not is_bank_admin))

    return (
        gr.update(visible=not is_bank_admin),
        gr.update(visible=is_bank_admin),
        cust_stats,
        admin_stats_html,
        card_html,
        card_info_md,
        recent_rows,
        otp_html,
        mut_rows,
        _render_transfer_policy_md(settings, tier_info),
        trf_preview_html,
        switcher_upd,
        logout_all_upd,
        False,
        toggle_btn,
        acc_rows,
        target_dd,
        treasury_md,
        treasury_rows,
        sub_tax,
        trf_fee,
        trf_tax,
        allow_reg,
        *premium_tabs,
        *priority_tabs,
    )


def handle_toggle_card_details(session_token: str, currently_revealed: bool):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return False, gr.update(), gr.update(), _bank_session_expired_toast(res_s)
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    if currently_revealed:
        return False, _render_debit_card_html(snapshot, None), _card_toggle_btn_update(snapshot, False), ""
    ok, err, details = get_revealed_card_details(session_token)
    if not ok:
        gr.Warning(err)
        return False, _render_debit_card_html(snapshot, None), _card_toggle_btn_update(snapshot, False), format_status_html(f"**Perhatian:** {err}")
    return True, _render_debit_card_html(snapshot, details), _card_toggle_btn_update(snapshot, True), ""


def handle_generate_demo_card(session_token: str, holder_name: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return _bank_session_expired_toast(res_s), gr.update(), gr.update(), gr.update(), False, gr.update()
    ok, msg, _ = create_demo_card(session_token, holder_name)
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    if ok:
        gr.Info("Kartu debit virtual berhasil dibuat.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        format_status_html(f"{prefix} {msg}"),
        _render_stats_html(snapshot),
        _render_debit_card_html(snapshot, None),
        _render_card_info_md(snapshot),
        False,
        _card_toggle_btn_update(snapshot, False),
    )


def handle_link_dummy_card(session_token: str, holder_name: str, card_number: str, expiry: str, cvv: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return _bank_session_expired_toast(res_s), gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), gr.update(), False, gr.update()
    ok, msg = link_dummy_card(session_token, holder_name, card_number, expiry, cvv)
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    if not ok:
        gr.Warning(msg)
        return (
            format_status_html(f"**Gagal:** {msg}"),
            _render_stats_html(snapshot),
            _render_debit_card_html(snapshot, None),
            _render_card_info_md(snapshot),
            gr.update(),
            gr.update(),
            gr.update(),
            False,
            _card_toggle_btn_update(snapshot, False),
        )
    gr.Info("Kartu debit dummy berhasil ditautkan.")
    return (
        format_status_html(f"**Berhasil:** {msg}"),
        _render_stats_html(snapshot),
        _render_debit_card_html(snapshot, None),
        _render_card_info_md(snapshot),
        "",
        "",
        "",
        False,
        _card_toggle_btn_update(snapshot, False),
    )


def handle_transfer_amount_preview(session_token: str, amount_raw):
    return _render_transfer_preview_html(preview_transfer_quote(session_token, amount_raw))


def handle_confirm_transfer(confirmed: bool):
    return gr.update(interactive=confirmed), f"p2p-{uuid.uuid4().hex}" if confirmed else ""


def handle_transfer_p2p(session_token: str, recipient: str, amount_raw, note: str, idempotency_key: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * (10 + 19 + 16)
    if idempotency_key and idempotency_key.strip():
        ok, msg = transfer_between_users(session_token, recipient, amount_raw, note, idempotency_key=idempotency_key)
    else:
        ok, msg = False, "Konfirmasi transfer terlebih dahulu."
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    premium_tabs = _build_premium_tabs_tuple(session_token, snapshot, is_customer=True)
    priority_tabs = _build_priority_tab_tuple(session_token, snapshot, is_customer=True)
    if ok:
        gr.Info("Transfer P2P berhasil dikirim.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        format_status_html(f"{prefix} {msg}"),
        _render_stats_html(snapshot),
        _render_debit_card_html(snapshot, None),
        _format_mutations(snapshot["mutations"], limit=5),
        _format_mutations(snapshot["mutations"]),
        _render_transfer_policy_md(snapshot["settings"], snapshot.get("tier")),
        _render_transfer_preview_html(_preview_quote_from_snapshot(snapshot, amount_raw)),
        False,
        _card_toggle_btn_update(snapshot, False),
        "" if ok else gr.update(),
        "" if ok else gr.update(),
        *premium_tabs,
        *priority_tabs,
    )


def handle_deposit(session_token: str, amount_raw, note: str, transfer_amount_raw=10_000):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * (8 + 19 + 16)
    ok, msg = deposit_wallet(session_token, amount_raw, note)
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    premium_tabs = _build_premium_tabs_tuple(session_token, snapshot, is_customer=True)
    priority_tabs = _build_priority_tab_tuple(session_token, snapshot, is_customer=True)
    if ok:
        gr.Info("Deposit saldo simulasi berhasil.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        format_status_html(f"{prefix} {msg}"),
        _render_stats_html(snapshot),
        _render_debit_card_html(snapshot, None),
        _format_mutations(snapshot["mutations"], limit=5),
        _format_mutations(snapshot["mutations"]),
        _render_transfer_policy_md(snapshot["settings"], snapshot.get("tier")),
        _render_transfer_preview_html(_preview_quote_from_snapshot(snapshot, transfer_amount_raw)),
        False,
        _card_toggle_btn_update(snapshot, False),
        *premium_tabs,
        *priority_tabs,
    )


# ─── Handlers Tab 9: Priority Lounge ───
def handle_wealth_refresh(session_token: str):
    ok, err, rep = get_wealth_dashboard_report(session_token)
    if not ok:
        gr.Warning(err or "Gagal memuat Wealth Dashboard.")
        return render_status_html("danger", f"**Gagal memuat Wealth Dashboard:** {err or 'Akses tidak tersedia atau sesi berakhir.'}")
    return _render_wealth_html(rep)


def handle_advisor_refresh(session_token: str):
    ok, err, rep = get_personal_advisor_report(session_token)
    if not ok:
        gr.Warning(err or "Gagal memuat Personal Advisor.")
        return render_status_html("danger", f"**Gagal memuat Personal Advisor:** {err or 'Akses tidak tersedia atau sesi berakhir.'}")
    return _render_advisor_html(rep)


def _priority_live_sync(session_token: str, status_html: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    user = res_s
    snap = get_bank_snapshot(user["username"], is_token=False)
    ok_w, _, w_rep = get_wealth_dashboard_report(session_token)
    ok_f, _, fx_rep = get_fx_wallet_report(session_token)
    ok_i, _, inv_rep = get_investment_portfolio_report(session_token)
    ok_ad, _, ad_rep = get_personal_advisor_report(session_token)
    return (
        status_html,
        _render_stats_html(snap),
        _render_debit_card_html(snap, None),
        _format_mutations(snap["mutations"], limit=5),
        _format_mutations(snap["mutations"]),
        _render_wealth_html(w_rep if ok_w else None),
        _render_fx_wallets_html(fx_rep if ok_f else None),
        _format_fx_tx_rows(fx_rep if ok_f else None),
        _render_inv_summary_html(inv_rep if ok_i else None),
        _format_inv_holdings_rows(inv_rep if ok_i else None),
        _format_inv_tx_rows(inv_rep if ok_i else None),
        _render_advisor_html(ad_rep if ok_ad else None),
    )


def handle_fx_convert(session_token: str, currency_code: str, dir_label: str, amount_raw, idem_key: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    direction = "fx_to_idr" if "Valas → IDR" in str(dir_label or "") else "idr_to_fx"
    ok, msg, _ = convert_currency(session_token, currency_code, direction, amount_raw, idempotency_key=(idem_key or None))
    if ok:
        gr.Info("Konversi valas berhasil.")
    else:
        gr.Warning(msg)
    return _priority_live_sync(session_token, format_status_html(f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}"))


def handle_inv_buy(session_token: str, code: str, amount_idr, idem_key: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    ok, msg, _ = trade_investment(session_token, code, "buy", amount_idr, idempotency_key=(idem_key or None))
    if ok:
        gr.Info("Pembelian unit investasi berhasil.")
    else:
        gr.Warning(msg)
    return _priority_live_sync(session_token, format_status_html(f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}"))


def handle_inv_sell(session_token: str, code: str, units_raw, sell_all: bool = False, idem_key: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    ok, msg, _ = trade_investment(session_token, code, "sell", units_raw, sell_all=sell_all, idempotency_key=(idem_key or None))
    if ok:
        gr.Info("Penjualan unit investasi berhasil.")
    else:
        gr.Warning(msg)
    return _priority_live_sync(session_token, format_status_html(f"{'**Berhasil:**' if ok else '**Gagal:**'} {msg}"))


def handle_adv_report_refresh(session_token: str, start_date: str, end_date: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return "", [], gr.update(value=None, visible=False), gr.update(value=None, visible=False), _bank_session_expired_toast(res_s)
    ok, msg, hp, cp, rep = generate_advanced_report_files(session_token, start_date=start_date, end_date=end_date)
    if not ok:
        gr.Warning(msg)
        return "", [], gr.update(value=None, visible=False), gr.update(value=None, visible=False), format_status_html(f"**Gagal:** {msg}")
    gr.Info("Laporan lanjutan siap diunduh.")
    return (
        _render_adv_summary_html(rep),
        _format_adv_table_rows(rep),
        gr.update(value=hp, visible=bool(hp)),
        gr.update(value=cp, visible=bool(cp)),
        render_status_html("success", f"**Siap diunduh:** {msg}"),
    )


# ─── Handlers Tab 6: Financial Analytics ───
def handle_analytics_refresh(session_token: str, month_key: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return gr.update(), gr.update(), gr.update(), render_status_html("danger", f"**Sesi berakhir:** {res_s}"), []
    ok, err, rep = get_financial_analytics_report(session_token, month_key=month_key)
    if not ok:
        user = res_s
        snap = get_bank_snapshot(user["username"], is_token=False)
        if err:
            gr.Warning(err)
        return (
            gr.update(visible=True, value=_render_locked_feature_html(
                "Financial Analytics",
                "Pantau ringkasan arus kas bulanan, distribusi kategori transaksi, serta pemisahan tegas antara pajak dan biaya administrasi.",
                ["Arus kas masuk vs keluar & tren 6 bulan", "Breakdown kategori transfer, pembelian, pajak, biaya admin & cashback", "Laporan audit-ready siap evaluasi"],
                snap.get("tier"),
            )),
            gr.update(visible=False),
            gr.update(choices=[], value=None),
            render_status_html("danger", f"**Gagal memuat analisis:** {err}") if err else "",
            [],
        )
    m_choices = _month_dropdown_choices(rep["available_months"], include_all=True)
    return (
        gr.update(visible=False, value=""),
        gr.update(visible=True),
        gr.update(choices=m_choices, value=rep["month_key"]),
        _render_analytics_html(rep),
        _format_analytics_table_rows(rep),
    )


# ─── Handlers Tab 7: Savings Goals ───
def _goals_outputs_from_res(ok: bool, msg: str, summary: dict, select_id: str | None = None):
    if ok:
        gr.Info(msg)
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    status_html = format_status_html(f"{prefix} {msg}")
    if not summary or not summary.get("allowed"):
        return gr.update(), gr.update(), gr.update(), gr.update(), status_html
    choices = _goals_dropdown_choices(summary)
    valid_ids = {v for _, v in choices}
    val = select_id if (select_id in valid_ids) else (choices[0][1] if choices else None)
    return (
        _render_goals_summary_html(summary),
        _render_goals_cards_html(summary),
        gr.update(choices=choices, value=val),
        gr.update(choices=choices, value=val),
        status_html,
    )


def handle_goal_create(session_token: str, name: str, target_rp, deadline: str, note: str):
    ok, msg, summary = create_savings_goal(session_token, name, target_rp, deadline, note)
    new_gid = summary["goals"][-1]["goal_id"] if (ok and summary.get("goals")) else None
    return (*_goals_outputs_from_res(ok, msg, summary, new_gid), "" if ok else gr.update(), "" if ok else gr.update(), "" if ok else gr.update())


def handle_goal_select_edit(session_token: str, goal_id: str):
    ok, _, summary = list_savings_goals(session_token)
    if not ok or not goal_id:
        return gr.update(), gr.update(), gr.update(), gr.update()
    target = next((g for g in summary.get("goals", []) if g["goal_id"] == goal_id), None)
    if not target:
        return gr.update(), gr.update(), gr.update(), gr.update()
    return target["name"], int(target["target_rp"]), target.get("deadline", ""), target.get("note", "")


def handle_goal_update(session_token: str, goal_id: str, name: str, target_rp, deadline: str, note: str):
    ok, msg, summary = update_savings_goal(session_token, goal_id, name, target_rp, deadline, note)
    return _goals_outputs_from_res(ok, msg, summary, goal_id)


def handle_goal_allocate(session_token: str, goal_id: str, amount_rp):
    ok, msg, summary = allocate_savings_goal(session_token, goal_id, amount_rp, direction="allocate")
    return _goals_outputs_from_res(ok, msg, summary, goal_id)


def handle_goal_withdraw(session_token: str, goal_id: str, amount_rp):
    ok, msg, summary = allocate_savings_goal(session_token, goal_id, amount_rp, direction="withdraw")
    return _goals_outputs_from_res(ok, msg, summary, goal_id)


def handle_goal_delete(session_token: str, goal_id: str):
    ok, msg, summary = delete_savings_goal(session_token, goal_id)
    return _goals_outputs_from_res(ok, msg, summary, None)


# ─── Handlers Tab 8: Monthly Statement ───
def handle_statement_refresh(session_token: str, month_key: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return gr.update(), gr.update(), gr.update(), "", [], gr.update(value=None, visible=False), gr.update(value=None, visible=False), _bank_session_expired_toast(res_s)
    ok, msg, html_p, csv_p, stmt = generate_monthly_statement_files(session_token, month_key=month_key)
    if not ok:
        user = res_s
        snap = get_bank_snapshot(user["username"], is_token=False)
        gr.Warning(msg)
        return (
            gr.update(visible=True, value=_render_locked_feature_html(
                "Monthly Statement (Laporan Bulanan)",
                "Akses dan unduh laporan rekening bulanan resmi lengkap dengan saldo awal, arus masuk/keluar, pajak, biaya admin, cashback, dan saldo akhir.",
                ["Rekonsiliasi saldo bulanan akurat & siap audit", "Ekspor e-Statement HTML siap cetak / Save-as-PDF", "Ekspor CSV UTF-8 BOM siap dibuka di Excel"],
                snap.get("tier"),
            )),
            gr.update(visible=False),
            gr.update(choices=[], value=None),
            "",
            [],
            gr.update(value=None, visible=False),
            gr.update(value=None, visible=False),
            format_status_html(f"**Gagal:** {msg}"),
        )
    s_choices = _month_dropdown_choices(stmt["available_months"], include_all=False)
    gr.Info("e-Statement bulanan siap diunduh.")
    return (
        gr.update(visible=False, value=""),
        gr.update(visible=True),
        gr.update(choices=s_choices, value=stmt["month_key"]),
        _render_statement_summary_html(stmt),
        _format_statement_rows(stmt),
        gr.update(value=html_p, visible=bool(html_p)),
        gr.update(value=csv_p, visible=bool(csv_p)),
        render_status_html("success", f"**Siap diunduh:** {msg}"),
    )


def handle_refresh_otp(session_token: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return _bank_session_expired_toast(res_s), gr.update(), gr.update()
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    return (
        render_status_html("info", f"Kotak masuk diperbarui ({snapshot['active_otp_count']} kode OTP aktif)."),
        _render_otp_inbox_html(snapshot["otp_inbox"]),
        _render_stats_html(snapshot),
    )


def handle_send_test_otp(session_token: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return _bank_session_expired_toast(res_s), gr.update(), gr.update()
    msg = push_test_otp(session_token)
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    gr.Info(f"OTP simulasi {msg['code']} dikirim.")
    return (
        format_status_html(f"**Berhasil:** Kode OTP simulasi `{msg['code']}` telah dikirim ke kotak masuk Anda."),
        _render_otp_inbox_html(snapshot["otp_inbox"]),
        _render_stats_html(snapshot),
    )


def handle_refresh_mutations(session_token: str, keyword: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return []
    user = res_s
    snapshot = get_bank_snapshot(user["username"], is_token=False)
    return _format_mutations(snapshot["mutations"], keyword=keyword)


def handle_treasury_filter(session_token: str, keyword: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return gr.update(), gr.update(), []
    treasury = get_bank_treasury_report(session_token)
    return (
        _render_admin_stats_html(treasury),
        _render_treasury_summary_md(treasury),
        _format_mutations(treasury["mutations"], keyword=keyword, limit=200),
    )


def handle_authority_refresh(session_token: str, treasury_keyword: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (gr.update(),) * 9 + (_bank_session_expired_toast(res_s),)
    admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, sub_tax, trf_fee, trf_tax, allow_reg = _build_authority_view(
        session_token, treasury_keyword=treasury_keyword
    )
    gr.Info("Data otoritas & kas bank diperbarui.")
    return (
        admin_stats_html,
        acc_rows,
        target_dd,
        treasury_md,
        treasury_rows,
        sub_tax,
        trf_fee,
        trf_tax,
        allow_reg,
        render_status_html("info", "Data otoritas & kas bank diperbarui."),
    )


def handle_authority_save_settings(session_token: str, sub_tax, trf_fee, trf_tax, allow_reg: bool):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 6
    ok, msg, saved = update_bank_settings(session_token, sub_tax, trf_fee, trf_tax, allow_reg)
    if ok:
        gr.Info("Kebijakan bank berhasil disimpan.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    reg_note = (
        "Buka rekening Celeste Bank baru yang terpisah dari akun AI Studio."
        if saved.get("allow_bank_registration", True)
        else "Pendaftaran nasabah baru sedang ditutup oleh Admin Celeste Bank."
    )
    return (
        format_status_html(f"{prefix} {msg}"),
        float(saved["subscription_tax_pct"]),
        int(saved["transfer_fee_rp"]),
        float(saved["transfer_tax_pct"]),
        bool(saved["allow_bank_registration"]),
        _render_transfer_policy_md(saved),
        reg_note,
    )


def handle_authority_block(session_token: str, target_user: str, reason: str, treasury_keyword: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (gr.update(),) * 5 + (_bank_session_expired_toast(res_s),)
    if not target_user:
        gr.Warning("Pilih akun nasabah terlebih dahulu.")
        return (gr.update(),) * 5 + (format_status_html("**Gagal:** Pilih akun nasabah terlebih dahulu."),)
    ok, msg = set_bank_account_block(session_token, target_user, blocked=True, reason=reason)
    if ok:
        gr.Info(f"Rekening {target_user} diblokir.")
    else:
        gr.Warning(msg)
    admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, *_ = _build_authority_view(
        session_token, treasury_keyword=treasury_keyword
    )
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, format_status_html(f"{prefix} {msg}")


def handle_authority_unblock(session_token: str, target_user: str, treasury_keyword: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (gr.update(),) * 5 + (_bank_session_expired_toast(res_s),)
    if not target_user:
        gr.Warning("Pilih akun nasabah terlebih dahulu.")
        return (gr.update(),) * 5 + (format_status_html("**Gagal:** Pilih akun nasabah terlebih dahulu."),)
    ok, msg = set_bank_account_block(session_token, target_user, blocked=False, reason="")
    if ok:
        gr.Info(f"Blokir rekening {target_user} dibuka.")
    else:
        gr.Warning(msg)
    admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, *_ = _build_authority_view(
        session_token, treasury_keyword=treasury_keyword
    )
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return admin_stats_html, acc_rows, target_dd, treasury_md, treasury_rows, format_status_html(f"{prefix} {msg}")


def _override_target_choices(session_token: str) -> list:
    choices = []
    for a in list_bank_accounts_for_authority(session_token):
        if a["role"] == "bank_admin":
            continue
        choices.append((f"{a['username']} ({a['account_number']}) — {format_tier_cell(a)}", a["username"]))
    return choices


def handle_audit_refresh(session_token: str, keyword: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return "", []
    audit = get_admin_transaction_audit(session_token, keyword=keyword)
    return render_audit_totals_md(audit), format_audit_rows(audit)


def handle_override_tab_load(session_token: str, current_target=None):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return gr.update(choices=[], value=None), []
    choices = _override_target_choices(session_token)
    valid = {v for _, v in choices}
    log_rows = format_override_log_rows(list_admin_audit_log(session_token))
    return gr.update(choices=choices, value=current_target if current_target in valid else None), log_rows


def handle_tier_override(session_token: str, target_user: str, tier_id: str, mode: str, lock_days, reason: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 5
    if not target_user:
        gr.Warning("Pilih nasabah terlebih dahulu.")
        return (format_status_html("**Gagal:** Pilih nasabah terlebih dahulu."), gr.update(), gr.update(), gr.update(), gr.update(), gr.update())
    ok, msg = override_customer_tier(
        session_token, target_user, tier_id, lock=(mode == "lock"), reason=reason, lock_days=lock_days,
    )
    if ok:
        gr.Info(f"Override tier {target_user} diterapkan.")
    else:
        gr.Warning(msg)
    admin_stats_html, acc_rows, *_ = _build_authority_view(session_token)
    dd, log_rows = handle_override_tab_load(session_token, target_user)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        format_status_html(f"{prefix} {msg}"),
        admin_stats_html,
        acc_rows,
        dd,
        log_rows,
        gr.update(value="") if ok else gr.update(),
    )


def handle_tier_override_release(session_token: str, target_user: str, reason: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 5
    if not target_user:
        gr.Warning("Pilih nasabah terlebih dahulu.")
        return (format_status_html("**Gagal:** Pilih nasabah terlebih dahulu."), gr.update(), gr.update(), gr.update(), gr.update(), gr.update())
    ok, msg = release_customer_tier_override(session_token, target_user, reason=reason)
    if ok:
        gr.Info(f"Override tier {target_user} dilepas.")
    else:
        gr.Warning(msg)
    admin_stats_html, acc_rows, *_ = _build_authority_view(session_token)
    dd, log_rows = handle_override_tab_load(session_token, target_user)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        format_status_html(f"{prefix} {msg}"),
        admin_stats_html,
        acc_rows,
        dd,
        log_rows,
        gr.update(value="") if ok else gr.update(),
    )


def _tier_cfg_tuple(cfg: dict, status_msg: str = ""):
    q = cfg.get("monthly_free_transfers", {})
    cb = cfg.get("cashback_rate_pct", {})
    fx = cfg.get("fx_rates_idr", {})
    return (
        status_msg,
        render_tier_config_summary_md(cfg),
        int(cfg.get("premium_min_balance_rp", 20_000_000)),
        int(cfg.get("priority_min_balance_rp", 75_000_000)),
        int(cfg.get("downgrade_grace_days", 30)),
        int(q.get("regular", 0)),
        float(cb.get("regular", 0.0)),
        int(q.get("premium", 20)),
        float(cb.get("premium", 1.0)),
        int(q.get("priority", 100)),
        float(cb.get("priority", 2.0)),
        int(fx.get("USD", 16_000)),
        int(fx.get("SGD", 11_900)),
        int(fx.get("EUR", 17_300)),
        int(fx.get("JPY", 106)),
    )


def _fx_dropdown_choices(cfg: dict | None = None) -> list:
    rates = get_fx_reference_rates(cfg)
    return [(f"{k} — {v['name']} ({format_rupiah(v['rate_idr'])})", k) for k, v in rates.items()]


def handle_tier_config_load(session_token: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 15
    cfg = get_tier_config()
    return _tier_cfg_tuple(cfg, "") + (gr.update(choices=_fx_dropdown_choices(cfg)),)


def handle_tier_config_save(
    session_token: str,
    prem_min,
    prio_min,
    grace_days,
    reg_q,
    reg_cb,
    prem_q,
    prem_cb,
    prio_q,
    prio_cb,
    fx_usd,
    fx_sgd,
    fx_eur,
    fx_jpy,
):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 17
    cur_cfg = get_tier_config()
    raw_cfg = {
        "premium_min_balance_rp": prem_min,
        "priority_min_balance_rp": prio_min,
        "downgrade_grace_days": grace_days,
        "monthly_free_transfers": {"regular": reg_q, "premium": prem_q, "priority": prio_q},
        "cashback_rate_pct": {"regular": reg_cb, "premium": prem_cb, "priority": prio_cb},
        "fx_rates_idr": {"USD": fx_usd, "SGD": fx_sgd, "EUR": fx_eur, "JPY": fx_jpy},
        "fx_spread_pct": cur_cfg.get("fx_spread_pct", DEFAULT_FX_SPREAD_PCT),
        "invest_fee_pct": cur_cfg.get("invest_fee_pct", DEFAULT_INVEST_FEE_PCT),
        "monthly_admin_fee_rp": dict(cur_cfg.get("monthly_admin_fee_rp", DEFAULT_MONTHLY_ADMIN_FEE_RP)),
        "max_arrears_months": int(cur_cfg.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS)),
    }
    ok, msg, saved = update_tier_config(session_token, raw_cfg)
    if ok:
        gr.Info("Konfigurasi tier berhasil disimpan.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    admin_stats_html, acc_rows, *_ = _build_authority_view(session_token)
    return _tier_cfg_tuple(saved, format_status_html(f"{prefix} {msg}")) + (
        gr.update(choices=_fx_dropdown_choices(saved)),
        admin_stats_html,
        acc_rows,
    )


def handle_tier_config_reset(session_token: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 17
    ok, msg, saved = reset_tier_config_to_default(session_token)
    if ok:
        gr.Info("Konfigurasi tier dikembalikan ke default.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    admin_stats_html, acc_rows, *_ = _build_authority_view(session_token)
    return _tier_cfg_tuple(saved, format_status_html(f"{prefix} {msg}")) + (
        gr.update(choices=_fx_dropdown_choices(saved)),
        admin_stats_html,
        acc_rows,
    )


def _monthly_fee_confirm_updates(max_arrears_raw, confirm_checked: bool = False, confirm_phrase: str = ""):
    try:
        m = parse_whole_number(str(max_arrears_raw).strip() if isinstance(max_arrears_raw, str) else max_arrears_raw) if max_arrears_raw not in (None, "") and not isinstance(max_arrears_raw, bool) else None
    except ValueError:
        m = None
    level = get_arrears_risk_level(m) if m is not None else "invalid"
    if level == "normal":
        return (
            gr.update(visible=False, value=False),
            gr.update(visible=False, value=""),
            gr.update(interactive=True),
        )
    if level in ("warn", "danger"):
        return (
            gr.update(visible=True),
            gr.update(visible=False, value=""),
            gr.update(interactive=bool(confirm_checked)),
        )
    if level == "critical":
        phrase_ok = str(confirm_phrase or "").strip() == ARREARS_CONFIRM_PHRASE
        return (
            gr.update(visible=False, value=False),
            gr.update(visible=True),
            gr.update(interactive=phrase_ok),
        )
    return (
        gr.update(visible=False, value=False),
        gr.update(visible=False, value=""),
        gr.update(interactive=False),
    )


def handle_monthly_fee_tab_load(session_token: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        gr.Warning(res_s)
        return (gr.update(),) * 12
    stats = get_monthly_admin_fee_stats(session_token)
    cfg = stats["tier_config"]
    mf = cfg.get("monthly_admin_fee_rp", DEFAULT_MONTHLY_ADMIN_FEE_RP)
    reg_v = int(mf.get("regular", DEFAULT_MONTHLY_ADMIN_FEE_RP["regular"]))
    prem_v = int(mf.get("premium", DEFAULT_MONTHLY_ADMIN_FEE_RP["premium"]))
    prio_v = int(mf.get("priority", DEFAULT_MONTHLY_ADMIN_FEE_RP["priority"]))
    max_arr = int(cfg.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS))
    cb_u, ph_u, btn_u = _monthly_fee_confirm_updates(max_arr, False, "")
    return (
        render_monthly_fee_summary_md(cfg, stats),
        reg_v,
        prem_v,
        prio_v,
        render_monthly_fee_impact_html(reg_v, prem_v, prio_v, stats),
        max_arr,
        render_arrears_friction_html(max_arr),
        render_arrears_simulation_table_html(reg_v, max_arr),
        cb_u,
        ph_u,
        btn_u,
        datetime.now().strftime("%Y-%m"),
    )


def handle_monthly_fee_live_change(
    session_token: str,
    reg_fee,
    prem_fee,
    prio_fee,
    max_arrears,
    confirm_cb,
    confirm_phrase,
):
    stats = None
    ok_s, user_s = _safe_bank_session(session_token)
    if ok_s and isinstance(user_s, dict) and user_s.get("role") == "bank_admin":
        try:
            stats = get_monthly_admin_fee_stats(session_token)
        except Exception:
            stats = None
    cb_u, ph_u, btn_u = _monthly_fee_confirm_updates(max_arrears, bool(confirm_cb), str(confirm_phrase or ""))
    return (
        render_monthly_fee_impact_html(reg_fee, prem_fee, prio_fee, stats),
        render_arrears_friction_html(max_arrears),
        render_arrears_simulation_table_html(reg_fee, max_arrears),
        cb_u,
        ph_u,
        btn_u,
    )


def handle_monthly_fee_config_save(
    session_token: str,
    reg_fee,
    prem_fee,
    prio_fee,
    max_arrears,
    confirm_cb,
    confirm_phrase,
):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 9
    ok, msg, saved = update_monthly_admin_fee_config(
        session_token,
        reg_fee,
        prem_fee,
        prio_fee,
        max_arrears,
        confirm_checked=bool(confirm_cb),
        confirm_phrase=str(confirm_phrase or ""),
    )
    if ok:
        gr.Info("Konfigurasi Biaya Admin Bulanan disimpan.")
    else:
        gr.Warning(msg)
    stats = get_monthly_admin_fee_stats(session_token)
    mf = saved.get("monthly_admin_fee_rp", DEFAULT_MONTHLY_ADMIN_FEE_RP)
    s_reg = int(mf.get("regular", DEFAULT_MONTHLY_ADMIN_FEE_RP["regular"]))
    s_prem = int(mf.get("premium", DEFAULT_MONTHLY_ADMIN_FEE_RP["premium"]))
    s_prio = int(mf.get("priority", DEFAULT_MONTHLY_ADMIN_FEE_RP["priority"]))
    s_max = int(saved.get("max_arrears_months", DEFAULT_MAX_ARREARS_MONTHS))
    cb_u, ph_u, btn_u = _monthly_fee_confirm_updates(s_max, False, "")
    admin_stats_html = _render_admin_stats_html(get_bank_treasury_report(session_token))
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    return (
        format_status_html(f"{prefix} {msg}"),
        render_monthly_fee_summary_md(saved, stats),
        render_monthly_fee_impact_html(s_reg, s_prem, s_prio, stats),
        render_arrears_friction_html(s_max),
        render_arrears_simulation_table_html(s_reg, s_max),
        cb_u,
        ph_u,
        btn_u,
        render_tier_config_summary_md(saved),
        admin_stats_html,
    )


def handle_monthly_fee_preview(session_token: str, period: str):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return _bank_session_expired_toast(res_s), "", []
    ok, msg, report = preview_monthly_admin_fee(session_token, period)
    if not ok:
        gr.Warning(msg)
        return format_status_html(f"**Gagal:** {msg}"), "", []
    return (
        format_status_html(msg),
        render_monthly_fee_preview_html(report),
        format_monthly_fee_preview_rows(report),
    )


def handle_monthly_fee_execute(session_token: str, period: str, treasury_kw: str = ""):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 7
    ok, msg, report = execute_monthly_admin_fee(session_token, period)
    if ok:
        gr.Info(f"Biaya Admin Bulanan periode {report.get('period', period)} selesai diproses.")
    else:
        gr.Warning(msg)
        return (
            format_status_html(f"**Gagal:** {msg}"),
            "",
            [],
            gr.update(),
            gr.update(),
            gr.update(),
            gr.update(),
            gr.update(),
        )
    stats = get_monthly_admin_fee_stats(session_token)
    admin_stats_html, acc_rows, _target_dd, treasury_md, treasury_rows, *_ = _build_authority_view(
        session_token, treasury_keyword=treasury_kw
    )
    return (
        format_status_html(f"**Berhasil:** {msg}"),
        render_monthly_fee_preview_html(report),
        format_monthly_fee_preview_rows(report),
        render_monthly_fee_summary_md(stats["tier_config"], stats),
        admin_stats_html,
        acc_rows,
        treasury_md,
        treasury_rows,
    )


# ─── Handlers Deposito Berjangka (Pilihan 2C-3, di luar AUTH_OUTPUT_COUNT = 71) ───

_TD_STATUS_FILTER_CHOICES = [
    ("Semua Status", "all"),
    ("Aktif", "active"),
    ("Jatuh Tempo (Siap Cair)", "matured"),
    ("Cair (Jatuh Tempo)", "settled"),
    ("Cair Dini", "broken_early"),
]


def _coerce_td_whole_number(val):
    """Ubah float bulat dari gr.Number (mis. 100000.0) ke int; biarkan pecahan/tipe lain agar ditolak fail-closed."""
    if isinstance(val, float) and val.is_integer():
        return int(val)
    return val


def _td_status_filter_value(raw: str | None):
    s = str(raw or "").strip().lower()
    if not s or s == "all":
        return None
    return s


def _td_tenor_choices(cfg: dict) -> list:
    tenors = (cfg or {}).get("tenors") or DEFAULT_TERM_DEPOSIT_TENORS
    return [
        (f"{int(d)} Hari ({float(r):g}% p.a.)", int(d))
        for d, r in sorted(tenors.items(), key=lambda kv: int(kv[0]))
    ]


def _td_open_contract_choices(contracts: List[dict]) -> list:
    choices = []
    for c in contracts or []:
        if not isinstance(c, dict):
            continue
        eff = str(c.get("effective_status") or c.get("status") or "").strip().lower()
        if eff not in ("active", "matured"):
            continue
        did = str(c.get("deposit_id", "")).strip()
        if not did:
            continue
        tag = "Siap Cair" if eff == "matured" else "Aktif"
        label = (
            f"{did} — {format_rupiah(c.get('principal_rp', 0))} "
            f"({int(c.get('tenor_days', 0) or 0)} hr, {tag})"
        )
        choices.append((label, did))
    return choices


def _td_early_break_warning_md(cfg: dict) -> str:
    pen_pct = float((cfg or {}).get("early_break_penalty_pct", DEFAULT_EARLY_BREAK_PENALTY_PCT))
    if pen_pct > 0:
        return (
            f"**Peringatan Pencairan Dini:** Bunga berjalan **hangus (0%)** dan dikenakan "
            f"**penalti {pen_pct:g}%** dari pokok (sesuai nilai yang terkunci saat pembukaan kontrak)."
        )
    return (
        "**Peringatan Pencairan Dini:** Bunga berjalan **hangus (0%)**. "
        "Konfigurasi saat ini mengenakan penalti pokok **0%** (mengikuti nilai terkunci saat kontrak dibuka)."
    )


def handle_admin_td_load(session_token: str, status_filter: str = "all"):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s or res_s.get("role") != "bank_admin":
        msg = res_s if not ok_s else "Akses ditolak: khusus Admin Celeste Bank."
        gr.Warning(msg)
        return (gr.update(),) * 10
    cfg = get_term_deposit_config()
    summary = get_term_deposit_summary()
    contracts = list_term_deposits(status=_td_status_filter_value(status_filter))
    tenors = cfg.get("tenors") or dict(DEFAULT_TERM_DEPOSIT_TENORS)
    return (
        render_admin_term_deposit_overview_html(summary, cfg),
        bool(cfg.get("enabled", True)),
        float(tenors.get(30, DEFAULT_TERM_DEPOSIT_TENORS[30])),
        float(tenors.get(90, DEFAULT_TERM_DEPOSIT_TENORS[90])),
        float(tenors.get(180, DEFAULT_TERM_DEPOSIT_TENORS[180])),
        int(cfg.get("min_principal_rp", DEFAULT_MIN_PRINCIPAL_RP)),
        int(cfg.get("max_active_per_account", DEFAULT_MAX_ACTIVE_PER_ACCOUNT)),
        float(cfg.get("early_break_penalty_pct", DEFAULT_EARLY_BREAK_PENALTY_PCT)),
        float(cfg.get("treasury_liquidity_buffer_ratio", DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO)),
        format_term_deposit_rows(contracts, include_username=True),
    )


def handle_admin_td_filter(session_token: str, status_filter: str = "all"):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s or res_s.get("role") != "bank_admin":
        return gr.update(), gr.update()
    cfg = get_term_deposit_config()
    summary = get_term_deposit_summary()
    contracts = list_term_deposits(status=_td_status_filter_value(status_filter))
    return (
        render_admin_term_deposit_overview_html(summary, cfg),
        format_term_deposit_rows(contracts, include_username=True),
    )


def handle_admin_td_save(
    session_token: str,
    enabled,
    rate_30,
    rate_90,
    rate_180,
    min_principal,
    max_active,
    penalty_pct,
    buffer_ratio,
    reason: str = "",
    status_filter: str = "all",
):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 5
    if res_s.get("role") != "bank_admin":
        msg = "Akses ditolak: hanya Admin Bank yang dapat mengubah konfigurasi deposito berjangka."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 5

    cur_cfg = get_term_deposit_config()
    tenors = dict(cur_cfg.get("tenors") or DEFAULT_TERM_DEPOSIT_TENORS)
    tenors[30] = rate_30
    tenors[90] = rate_90
    tenors[180] = rate_180
    raw_cfg = {
        "enabled": enabled,
        "tenors": tenors,
        "min_principal_rp": _coerce_td_whole_number(min_principal),
        "max_active_per_account": _coerce_td_whole_number(max_active),
        "early_break_penalty_pct": penalty_pct,
        "treasury_liquidity_buffer_ratio": buffer_ratio,
    }
    try:
        ok, msg, saved = update_term_deposit_config(session_token, raw_cfg, reason=str(reason or ""))
    except Exception:
        _logger.exception("Gagal menyimpan konfigurasi deposito berjangka")
        err_msg = "Gagal menyimpan konfigurasi deposito berjangka. Periksa kembali input Anda."
        gr.Warning(err_msg)
        return (format_status_html(f"**Gagal:** {err_msg}"),) + (gr.update(),) * 5

    if not ok:
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 5

    gr.Info("Konfigurasi Deposito Berjangka disimpan.")
    summary = get_term_deposit_summary()
    contracts = list_term_deposits(status=_td_status_filter_value(status_filter))
    ovr_rows = format_override_log_rows(list_admin_audit_log(session_token))
    admin_stats_html = _render_admin_stats_html(get_bank_treasury_report(session_token))
    return (
        format_status_html(f"**Berhasil:** {msg}"),
        render_admin_term_deposit_overview_html(summary, saved),
        format_term_deposit_rows(contracts, include_username=True),
        ovr_rows,
        admin_stats_html,
        "",
    )


def _build_customer_td_panel(username: str, principal_raw, tenor_raw):
    cfg = get_term_deposit_config()
    summary = get_term_deposit_summary(username)
    contracts = list_term_deposits(username)
    t_choices = _td_tenor_choices(cfg)
    valid_tenors = [val for _lbl, val in t_choices]
    coerced_tenor = _coerce_td_whole_number(tenor_raw)
    selected_tenor = coerced_tenor if coerced_tenor in valid_tenors else (valid_tenors[0] if valid_tenors else None)
    c_choices = _td_open_contract_choices(contracts)
    selected_contract = c_choices[0][1] if c_choices else None
    rows = format_term_deposit_rows(contracts, include_username=False)
    empty_html = _table_empty_html(
        rows,
        "Belum ada kontrak deposito berjangka",
        "Pilih nominal dan tenor di atas untuk membuka kontrak deposito pertama Anda.",
    )
    return (
        render_customer_term_deposit_rules_html(cfg, summary),
        gr.update(choices=t_choices, value=selected_tenor),
        render_customer_term_deposit_preview_html(principal_raw, selected_tenor, cfg),
        empty_html,
        rows,
        gr.update(choices=c_choices, value=selected_contract),
        _td_early_break_warning_md(cfg),
        False,
    )


def handle_customer_td_load(session_token: str, principal_raw, tenor_raw):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s or res_s.get("role") == "bank_admin":
        msg = res_s if not ok_s else "Akses ditolak: fitur deposito berjangka khusus nasabah."
        gr.Warning(msg)
        return (gr.update(),) * 8
    return _build_customer_td_panel(res_s["username"], principal_raw, tenor_raw)


def handle_customer_td_preview(session_token: str, principal_raw, tenor_raw):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s or res_s.get("role") == "bank_admin":
        return gr.update()
    cfg = get_term_deposit_config()
    return render_customer_term_deposit_preview_html(principal_raw, tenor_raw, cfg)


def handle_customer_td_open(session_token: str, principal_raw, tenor_raw):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    if res_s.get("role") == "bank_admin":
        msg = "Akses ditolak: akun Admin Bank tidak dapat membuka deposito berjangka."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 11

    uname = res_s["username"]
    ok, msg, _contract = open_term_deposit(
        uname,
        _coerce_td_whole_number(principal_raw),
        _coerce_td_whole_number(tenor_raw),
        session_token=session_token,
    )
    if ok:
        gr.Info("Kontrak deposito berjangka berhasil dibuka.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    panel = _build_customer_td_panel(uname, principal_raw, tenor_raw)
    snapshot = get_bank_snapshot(uname, is_token=False)
    return (
        format_status_html(f"{prefix} {msg}"),
        *panel,
        _render_stats_html(snapshot),
        _format_mutations(snapshot["mutations"], limit=5),
        _format_mutations(snapshot["mutations"]),
    )


def handle_customer_td_settle(session_token: str, deposit_id: str, principal_raw, tenor_raw):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    if res_s.get("role") == "bank_admin":
        msg = "Akses ditolak: fitur deposito berjangka khusus nasabah."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 11

    did = str(deposit_id or "").strip()
    if not did:
        msg = "Pilih kontrak deposito terlebih dahulu."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 11

    uname = res_s["username"]
    ok, msg, _contract = mature_or_settle_term_deposit(uname, did, session_token=session_token)
    if ok:
        gr.Info("Deposito berjangka berhasil dicairkan.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    panel = _build_customer_td_panel(uname, principal_raw, tenor_raw)
    snapshot = get_bank_snapshot(uname, is_token=False)
    return (
        format_status_html(f"{prefix} {msg}"),
        *panel,
        _render_stats_html(snapshot),
        _format_mutations(snapshot["mutations"], limit=5),
        _format_mutations(snapshot["mutations"]),
    )


def handle_customer_td_break_early(
    session_token: str,
    deposit_id: str,
    confirm_checked,
    principal_raw,
    tenor_raw,
):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s),) + (gr.update(),) * 11
    if res_s.get("role") == "bank_admin":
        msg = "Akses ditolak: fitur deposito berjangka khusus nasabah."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 11

    did = str(deposit_id or "").strip()
    if not did:
        msg = "Pilih kontrak deposito terlebih dahulu."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 11
    if not bool(confirm_checked):
        msg = "Centang konfirmasi pencairan dini (bunga hangus 0%) terlebih dahulu."
        gr.Warning(msg)
        return (format_status_html(f"**Gagal:** {msg}"),) + (gr.update(),) * 11

    uname = res_s["username"]
    ok, msg, _contract = break_term_deposit_early(uname, did, session_token=session_token)
    if ok:
        gr.Info("Deposito berjangka dicairkan dini.")
    else:
        gr.Warning(msg)
    prefix = "**Berhasil:**" if ok else "**Gagal:**"
    panel = _build_customer_td_panel(uname, principal_raw, tenor_raw)
    snapshot = get_bank_snapshot(uname, is_token=False)
    return (
        format_status_html(f"{prefix} {msg}"),
        *panel,
        _render_stats_html(snapshot),
        _format_mutations(snapshot["mutations"], limit=5),
        _format_mutations(snapshot["mutations"]),
    )


def _table_empty_html(rows, title: str, subtitle: str = "") -> str:
    return "" if rows else render_empty_state_html(title, subtitle)


def _sync_bank_empty_banners(session_token: str, mut_kw: str = "", treas_kw: str = "", audit_kw: str = "", stmt_month: str = ""):
    ok_s, user = _safe_bank_session(session_token)
    if not ok_s:
        return ("",) * 10 + (gr.update(interactive=False), gr.update(interactive=False))

    is_admin = (user.get("role") == "bank_admin")
    if is_admin:
        treas = get_bank_treasury_report(session_token)
        t_rows = _format_mutations(treas.get("mutations", []), keyword=treas_kw, limit=200)
        acc_rows = list_bank_accounts_for_authority(session_token)
        aud = get_admin_transaction_audit(session_token, keyword=audit_kw)
        a_rows = format_audit_rows(aud)
        ovr_rows = format_override_log_rows(list_admin_audit_log(session_token))
        return (
            "", "", "", "", "",
            _table_empty_html(
                t_rows,
                "Tidak ada mutasi kas yang cocok" if str(treas_kw or "").strip() else "Belum ada mutasi kas bank",
                "Pendapatan pajak dan biaya admin akan tercatat otomatis di sini.",
            ),
            _table_empty_html(
                acc_rows,
                "Belum ada rekening nasabah terdaftar",
                "Nasabah baru yang mendaftar di /bank/ akan tampil di tabel ini.",
            ),
            _table_empty_html(
                a_rows,
                "Tidak ada transaksi audit yang cocok" if str(audit_kw or "").strip() else "Belum ada transaksi audit tercatat",
                "Ubah kata kunci pencarian atau tunggu aktivitas transaksi baru.",
            ),
            _table_empty_html(
                ovr_rows,
                "Belum ada riwayat override tier",
                "Setiap override atau pelepasan tier manual oleh Admin Bank tercatat di sini.",
            ),
            "",
            gr.update(interactive=False),
            gr.update(interactive=False),
        )

    snap = get_bank_snapshot(user["username"], is_token=False)
    rec_rows = _format_mutations(snap.get("mutations", []), limit=5)
    mut_rows = _format_mutations(snap.get("mutations", []), keyword=mut_kw)
    ok_st, _, stmt_rep = get_monthly_statement_report(session_token, month_key=stmt_month or None)
    st_rows = _format_statement_rows(stmt_rep) if ok_st and stmt_rep else []
    ok_fx, _, fx_rep = get_fx_wallet_report(session_token)
    fx_rows = _format_fx_tx_rows(fx_rep if ok_fx else None)
    ok_inv, _, inv_rep = get_investment_portfolio_report(session_token)
    inv_rows = _format_inv_tx_rows(inv_rep if ok_inv else None)
    ok_g, _, g_sum = list_savings_goals(session_token)
    g_has = bool(ok_g and g_sum and g_sum.get("allowed") and g_sum.get("goals"))
    g_empty = (
        ""
        if g_has
        else render_empty_state_html(
            "Belum ada target tabungan",
            "Buat target tabungan baru di atas terlebih dahulu sebelum mengalokasikan atau menarik dana virtual.",
        )
    )
    return (
        _table_empty_html(
            rec_rows,
            "Belum ada transaksi terbaru",
            "Mulai dengan Deposit Saldo Simulasi atau terima transfer dari nasabah lain.",
        ),
        _table_empty_html(
            mut_rows,
            "Tidak ada mutasi yang cocok" if str(mut_kw or "").strip() else "Belum ada riwayat mutasi",
            "Ubah kata kunci pencarian atau lakukan transaksi pertama Anda.",
        ),
        _table_empty_html(
            st_rows,
            "Belum ada mutasi pada periode ini",
            "Pilih periode bulan lain atau lakukan transaksi untuk melihat rincian e-Statement.",
        ),
        _table_empty_html(
            fx_rows,
            "Belum ada riwayat konversi valas",
            "Pilih mata uang dan arah konversi di atas untuk mulai menukar saldo.",
        ),
        _table_empty_html(
            inv_rows,
            "Belum ada riwayat transaksi investasi",
            "Beli unit instrumen investasi di atas untuk mulai membangun portofolio virtual.",
        ),
        "", "", "", "",
        g_empty,
        gr.update(interactive=g_has),
        gr.update(interactive=g_has),
    )


def _market_sim_target_choices(session_token: str) -> list:
    choices = [("Semua Nasabah", "__ALL__")]
    for a in list_bank_accounts_for_authority(session_token):
        if a["role"] == "bank_admin":
            continue
        choices.append((f"{a['username']} ({a['account_number']}) — {format_tier_cell(a)}", a["username"]))
    return choices


def _render_admin_market_panel_html(session_token: str, target_user=None) -> str:
    ok, _msg, overview = get_admin_market_overview(session_token, target_identifier=target_user)
    if not ok:
        return ""
    return render_admin_market_monitor_html(overview)


def handle_admin_market_sim_load(session_token: str, current_target=None):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s or res_s.get("role") != "bank_admin":
        return gr.update(choices=[("Semua Nasabah", "__ALL__")], value="__ALL__"), ""
    choices = _market_sim_target_choices(session_token)
    valid = {v for _, v in choices}
    selected = current_target if current_target in valid else "__ALL__"
    monitor_html = _render_admin_market_panel_html(session_token, selected)
    return gr.update(choices=choices, value=selected), monitor_html


def handle_admin_market_target_change(session_token: str, target_user=None):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s or res_s.get("role") != "bank_admin":
        return ""
    return _render_admin_market_panel_html(session_token, target_user)


def handle_admin_market_simulate_day(session_token: str, target_user: str, step_days=1, reset: bool = False):
    ok_s, res_s = _safe_bank_session(session_token)
    if not ok_s:
        return (_bank_session_expired_toast(res_s), gr.update(), gr.update(), gr.update(), gr.update())
    if res_s.get("role") != "bank_admin":
        gr.Warning("Akses ditolak.")
        return (format_status_html("**Gagal:** Akses ditolak."), gr.update(), gr.update(), gr.update(), gr.update())
    ok, msg, _ = advance_market_simulation_day(
        session_token,
        step_days=step_days,
        reset=reset,
        target_identifier=target_user,
    )
    if ok:
        gr.Info("Simulasi hari pasar diperbarui.")
        admin_stats_html, acc_rows, *_ = _build_authority_view(session_token)
        sim_dd, monitor_html = handle_admin_market_sim_load(session_token, target_user)
        return format_status_html(f"**Berhasil:** {msg}"), admin_stats_html, acc_rows, sim_dd, monitor_html
    gr.Warning(msg)
    return format_status_html(f"**Gagal:** {msg}"), gr.update(), gr.update(), gr.update(), gr.update()


def _sync_bank_extras(session_token: str):
    """Bersihkan status & tabel Admin Tahap 5A/5B saat ganti akun/logout & segarkan kurs FX dropdown."""
    cfg = get_tier_config()
    fx_upd = gr.update(choices=_fx_dropdown_choices(cfg))
    ok_s, res_s = _safe_bank_session(session_token)
    if ok_s and res_s.get("role") == "bank_admin":
        sim_dd_upd = gr.update(choices=_market_sim_target_choices(session_token), value="__ALL__")
        market_monitor_html = _render_admin_market_panel_html(session_token, "__ALL__")
    else:
        sim_dd_upd = gr.update(choices=[("Semua Nasabah", "__ALL__")], value="__ALL__")
        market_monitor_html = ""
    return (
        "",  # goals_status_md
        "",  # fx_status_md
        "",  # inv_status_md
        "",  # ovr_status_md
        "",  # cfg_status_md
        "",  # audit_totals_md
        [],  # audit_table
        gr.update(choices=[], value=None),  # ovr_target_dd
        [],  # ovr_log_table
        fx_upd,  # fx_currency_dd
        "",  # admin_sim_status_md
        sim_dd_upd,  # admin_sim_target_dd
        market_monitor_html,  # admin_market_monitor_html
    )


# ─── Helpers & Handlers Simulasi & Kalkulator (Tahap 2B, read-only & di luar AUTH_OUTPUT_COUNT = 71) ───

_CALC_MAX_RP = 1_000_000_000_000_000
_CALC_MAX_PERIODS = 1_200
_CALC_WEEKS_PER_MONTH = 4


def _format_int_id(value: int) -> str:
    return f"{int(value):,}".replace(",", ".")


def _format_decimal_id(value: float, digits: int = 2) -> str:
    formatted = f"{float(value):,.{digits}f}"
    if "." in formatted:
        whole, frac = formatted.split(".", 1)
        frac = frac.rstrip("0")
        whole_id = whole.replace(",", ".")
        return f"{whole_id},{frac}" if frac else whole_id
    return formatted.replace(",", ".")


def _parse_calc_whole_int(
    raw,
    *,
    field_label: str,
    allow_empty_as_zero: bool = False,
    min_value: int = 0,
    max_value: int = _CALC_MAX_RP,
) -> tuple[bool, str, int | None]:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if allow_empty_as_zero:
            return True, "", 0
        return False, f"{field_label} wajib diisi.", None
    if isinstance(raw, bool):
        return False, f"{field_label} harus berupa angka bulat yang valid.", None
    if isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return False, f"{field_label} harus berupa angka bulat terbatas.", None
        candidate = int(raw)
    elif isinstance(raw, int):
        candidate = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if len(text) > 64:
            return False, f"{field_label} terlalu panjang atau tidak valid.", None
        if not text.isascii():
            return False, f"{field_label} hanya boleh berisi digit angka bulat.", None
        digits = text[1:] if text.startswith("-") else text
        if not digits or not digits.isdecimal():
            return False, f"{field_label} harus berupa bilangan bulat tanpa desimal/simbol.", None
        candidate = text
    else:
        return False, f"{field_label} harus berupa angka bulat yang valid.", None

    try:
        value = parse_whole_number(candidate)
    except ValueError:
        return False, f"{field_label} harus berupa bilangan bulat yang valid.", None

    if value < 0:
        return False, f"{field_label} tidak boleh bernilai negatif.", None
    if value < min_value:
        return False, f"{field_label} harus minimal {_format_int_id(min_value)}.", None
    if value > max_value:
        return False, f"{field_label} terlalu besar (maksimal {_format_int_id(max_value)}).", None
    return True, "", value


def _coerce_ui_whole_int_for_shop(raw):
    """Ubah float bulat terbatas dari gr.Number menjadi int; nilai lain diteruskan apa adanya."""
    if type(raw) is float and math.isfinite(raw) and raw.is_integer():
        return int(raw)
    return raw


def calculate_periodic_deposit_plan(
    initial_raw,
    target_raw,
    mode: str,
    period_unit: str,
    period_count_raw=None,
    routine_amount_raw=None,
) -> tuple[bool, str, dict | None]:
    """Kalkulator murni setoran berkala (tanpa I/O, tanpa lock)."""
    if not isinstance(mode, str) or mode not in ("target_period", "estimate_time"):
        return False, "Mode perhitungan tidak valid.", None
    if not isinstance(period_unit, str) or period_unit not in ("minggu", "bulan"):
        return False, "Satuan periode tidak valid. Pilih minggu atau bulan.", None

    ok_init, msg_init, initial_rp = _parse_calc_whole_int(
        initial_raw,
        field_label="Saldo Awal",
        allow_empty_as_zero=True,
        min_value=0,
        max_value=_CALC_MAX_RP,
    )
    if not ok_init:
        return False, msg_init, None

    ok_target, msg_target, target_rp = _parse_calc_whole_int(
        target_raw,
        field_label="Target Nominal",
        allow_empty_as_zero=False,
        min_value=1,
        max_value=_CALC_MAX_RP,
    )
    if not ok_target:
        return False, msg_target, None

    already_reached = initial_rp >= target_rp
    shortfall_rp = max(0, target_rp - initial_rp)
    surplus_rp = max(0, initial_rp - target_rp)
    progress_pct = 100.0 if already_reached else min(100.0, (initial_rp / target_rp) * 100.0)

    if already_reached:
        return True, "", {
            "mode": mode,
            "period_unit": period_unit,
            "initial_rp": initial_rp,
            "target_rp": target_rp,
            "shortfall_rp": 0,
            "surplus_rp": surplus_rp,
            "already_reached": True,
            "progress_pct": 100.0,
            "period_count": 0,
            "routine_rp": 0,
            "weekly_deposit_rp": 0,
            "monthly_deposit_rp": 0,
            "estimated_weeks": 0,
            "estimated_months_exact": 0.0,
            "estimated_months_ceil": 0,
        }

    period_count = 0
    routine_rp = 0
    if mode == "target_period":
        ok_p, msg_p, period_count = _parse_calc_whole_int(
            period_count_raw,
            field_label="Jumlah Periode",
            allow_empty_as_zero=False,
            min_value=1,
            max_value=_CALC_MAX_PERIODS,
        )
        if not ok_p:
            return False, msg_p, None
        if period_unit == "bulan":
            total_months = period_count
            total_weeks = period_count * _CALC_WEEKS_PER_MONTH
            monthly_deposit_rp = (shortfall_rp + total_months - 1) // total_months
            weekly_deposit_rp = (shortfall_rp + total_weeks - 1) // total_weeks
            estimated_months_exact = float(total_months)
            estimated_months_ceil = total_months
        else:
            total_weeks = period_count
            weekly_deposit_rp = (shortfall_rp + total_weeks - 1) // total_weeks
            monthly_deposit_rp = min(
                shortfall_rp,
                (shortfall_rp * _CALC_WEEKS_PER_MONTH + total_weeks - 1) // total_weeks,
            )
            estimated_months_exact = round(total_weeks / _CALC_WEEKS_PER_MONTH, 2)
            estimated_months_ceil = (total_weeks + _CALC_WEEKS_PER_MONTH - 1) // _CALC_WEEKS_PER_MONTH
    else:
        ok_r, msg_r, routine_rp = _parse_calc_whole_int(
            routine_amount_raw,
            field_label="Setoran Rutin",
            allow_empty_as_zero=False,
            min_value=1,
            max_value=_CALC_MAX_RP,
        )
        if not ok_r:
            return False, msg_r, None
        if period_unit == "minggu":
            weekly_deposit_rp = routine_rp
            monthly_deposit_rp = routine_rp * _CALC_WEEKS_PER_MONTH
            total_weeks = (shortfall_rp + routine_rp - 1) // routine_rp
            estimated_months_exact = round(total_weeks / _CALC_WEEKS_PER_MONTH, 2)
            estimated_months_ceil = (total_weeks + _CALC_WEEKS_PER_MONTH - 1) // _CALC_WEEKS_PER_MONTH
        else:
            monthly_deposit_rp = routine_rp
            weekly_deposit_rp = (routine_rp + _CALC_WEEKS_PER_MONTH - 1) // _CALC_WEEKS_PER_MONTH
            estimated_months_ceil = (shortfall_rp + routine_rp - 1) // routine_rp
            estimated_months_exact = float(estimated_months_ceil)
            total_weeks = estimated_months_ceil * _CALC_WEEKS_PER_MONTH

    return True, "", {
        "mode": mode,
        "period_unit": period_unit,
        "initial_rp": initial_rp,
        "target_rp": target_rp,
        "shortfall_rp": shortfall_rp,
        "surplus_rp": 0,
        "already_reached": False,
        "progress_pct": progress_pct,
        "period_count": period_count,
        "routine_rp": routine_rp,
        "weekly_deposit_rp": weekly_deposit_rp,
        "monthly_deposit_rp": monthly_deposit_rp,
        "estimated_weeks": total_weeks,
        "estimated_months_exact": estimated_months_exact,
        "estimated_months_ceil": estimated_months_ceil,
    }


def _render_periodic_deposit_html(ok: bool, msg: str, result: dict | None) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    if not ok or not isinstance(result, dict):
        return (
            '<div class="cb-calc-panel">'
            f'<div class="cb-calc-alert cb-calc-alert-danger">{esc(msg or "Input kalkulator tidak valid.")}</div>'
            '</div>'
        )

    pct = max(0.0, min(100.0, float(result.get("progress_pct", 0.0))))
    pct_label = esc(_format_decimal_id(pct, 1))
    init_str = esc(format_rupiah(result["initial_rp"]))
    target_str = esc(format_rupiah(result["target_rp"]))

    if result.get("already_reached"):
        surplus_rp = int(result.get("surplus_rp", 0))
        surplus_note = (
            f" Saldo awal melebihi target sebesar <strong class=\"cb-calc-num\">{esc(format_rupiah(surplus_rp))}</strong>."
            if surplus_rp > 0
            else " Saldo awal tepat memenuhi nominal target."
        )
        return (
            '<div class="cb-calc-panel">'
            '<div class="cb-calc-head">'
            '<div class="cb-calc-title">Hasil Kalkulasi Setoran Berkala</div>'
            '<span class="cb-calc-badge cb-calc-badge-ok">Target Tercapai</span>'
            '</div>'
            f'<div class="cb-calc-alert cb-calc-alert-success"><strong>Target sudah tercapai!</strong>{surplus_note}</div>'
            '<div class="cb-calc-progress-wrap">'
            f'<div class="cb-calc-progress-meta"><span>Progres Saldo Awal terhadap Target</span><span class="cb-calc-num">{pct_label}%</span></div>'
            '<div class="cb-calc-progress-track"><div class="cb-calc-progress-fill cb-calc-progress-fill-done" style="width: 100.0%;"></div></div>'
            '</div>'
            '<div class="cb-calc-kpi-grid">'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Kekurangan Dana</div><div class="cb-calc-kpi-val">{esc(format_rupiah(0))}</div></div>'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Saldo Awal</div><div class="cb-calc-kpi-val">{init_str}</div></div>'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Target Nominal</div><div class="cb-calc-kpi-val">{target_str}</div></div>'
            '</div>'
            '</div>'
        )

    shortfall_str = esc(format_rupiah(result["shortfall_rp"]))
    weekly_str = esc(format_rupiah(result["weekly_deposit_rp"]))
    monthly_str = esc(format_rupiah(result["monthly_deposit_rp"]))
    est_weeks = int(result["estimated_weeks"])
    est_months_exact = float(result["estimated_months_exact"])
    est_months_ceil = int(result["estimated_months_ceil"])
    mode = result["mode"]
    unit_label = "minggu" if result["period_unit"] == "minggu" else "bulan"

    if mode == "target_period":
        mode_badge = "Hitung Setoran per Periode"
        period_str = esc(_format_int_id(result["period_count"]))
        sub_note = f"Target dikejar dalam {period_str} {esc(unit_label)}."
        kpi_cards = (
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Kekurangan Dana</div><div class="cb-calc-kpi-val">{shortfall_str}</div></div>'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Setoran / Minggu</div><div class="cb-calc-kpi-val">{weekly_str}</div></div>'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Setoran / Bulan</div><div class="cb-calc-kpi-val">{monthly_str}</div></div>'
        )
    else:
        mode_badge = "Hitung Estimasi Waktu Capai"
        routine_str = esc(format_rupiah(result["routine_rp"]))
        sub_note = f"Setoran rutin {routine_str} per {esc(unit_label)}."
        months_disp = _format_decimal_id(est_months_exact, 2)
        year_note = ""
        if est_months_ceil >= 12:
            years = est_months_ceil // 12
            rem_m = est_months_ceil % 12
            year_note = f" (~{years} thn {rem_m} bln)" if rem_m else f" (~{years} thn)"
        kpi_cards = (
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Kekurangan Dana</div><div class="cb-calc-kpi-val">{shortfall_str}</div></div>'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Estimasi Minggu</div><div class="cb-calc-kpi-val">{esc(_format_int_id(est_weeks))} minggu</div></div>'
            f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Estimasi Bulan</div><div class="cb-calc-kpi-val">{esc(months_disp)} bulan{esc(year_note)}</div></div>'
        )

    return (
        '<div class="cb-calc-panel">'
        '<div class="cb-calc-head">'
        '<div class="cb-calc-title">Hasil Kalkulasi Setoran Berkala</div>'
        f'<span class="cb-calc-badge">{esc(mode_badge)}</span>'
        '</div>'
        '<div class="cb-calc-progress-wrap">'
        f'<div class="cb-calc-progress-meta"><span>Progres Saldo Awal ({init_str} dari {target_str})</span><span class="cb-calc-num">{pct_label}%</span></div>'
        f'<div class="cb-calc-progress-track"><div class="cb-calc-progress-fill" style="width: {pct:.1f}%;"></div></div>'
        '</div>'
        f'<div class="cb-calc-kpi-grid">{kpi_cards}</div>'
        '<div class="cb-calc-rows">'
        f'<div class="cb-calc-row"><span>Ringkasan rencana</span><span class="cb-calc-row-val">{sub_note}</span></div>'
        f'<div class="cb-calc-row"><span>Setoran ekuivalen mingguan / bulanan</span><span class="cb-calc-row-val">{weekly_str} / minggu &middot; {monthly_str} / bulan</span></div>'
        f'<div class="cb-calc-row"><span>Durasi hingga tercapai (pembulatan ke atas)</span><span class="cb-calc-row-val">{esc(_format_int_id(est_weeks))} minggu &middot; {esc(_format_int_id(est_months_ceil))} bulan penuh</span></div>'
        '</div>'
        '<div class="cb-calc-disclaimer">'
        'Asumsi simulasi: 1 bulan = 4 minggu, tanpa bunga/imbal hasil, dan nominal setoran maupun durasi dibulatkan ke atas agar target tetap tercapai.'
        '</div>'
        '</div>'
    )


def handle_calc_deposit_mode_change(mode: str):
    is_target = (mode != "estimate_time")
    return gr.update(visible=is_target), gr.update(visible=not is_target)


def handle_calc_periodic_deposit(
    initial_raw,
    target_raw,
    mode: str,
    period_unit: str,
    period_count_raw,
    routine_amount_raw,
) -> str:
    ok, msg, res = calculate_periodic_deposit_plan(
        initial_raw,
        target_raw,
        mode,
        period_unit,
        period_count_raw=period_count_raw,
        routine_amount_raw=routine_amount_raw,
    )
    return _render_periodic_deposit_html(ok, msg, res)


def _load_active_shop_economy_config() -> dict:
    """Lazy read kebijakan aktif ekonomi Work/Shop (bercache, tanpa lock/tulis)."""
    import work_service

    return work_service.get_active_work_economy_config()


def _render_shop_fx_placeholder_html() -> str:
    return (
        '<div class="cb-calc-panel">'
        '<div class="cb-calc-head">'
        '<div class="cb-calc-title">Estimasi Kurs Rupiah &harr; Celeste Coin</div>'
        '<span class="cb-calc-badge">Read-Only</span>'
        '</div>'
        '<div class="cb-calc-disclaimer">'
        'Pilih arah konversi, masukkan nominal bulat positif, lalu klik <strong>Hitung Estimasi</strong> atau '
        '<strong>Perbarui Kebijakan</strong> untuk membaca kurs dan aturan biaya aktif.'
        '</div>'
        '</div>'
    )


def _render_shop_fx_estimate_html(ok: bool, msg: str, estimate: dict | None) -> str:
    esc = lambda v: html.escape(str(v), quote=True)
    if not ok or not isinstance(estimate, dict):
        return (
            '<div class="cb-calc-panel">'
            f'<div class="cb-calc-alert cb-calc-alert-danger">{esc(msg or "Estimasi kurs tidak dapat dihitung.")}</div>'
            '</div>'
        )

    is_topup = (estimate["kind"] == "topup")
    policy_ver = int(estimate.get("policy_version", 0))
    policy_label = f"Kebijakan v{policy_ver}" if policy_ver > 0 else "Kebijakan Bawaan v0"
    dir_title = "Top-Up: Rupiah -> Celeste Coin" if is_topup else "Cashout: Celeste Coin -> Rupiah"
    rate_str = esc(format_rupiah(estimate["idr_per_coin"]))
    gross_str = esc(format_rupiah(estimate["gross_rp"]))
    fee_pct = int(estimate["fee_pct"])
    fee_rp_str = esc(format_rupiah(estimate["fee_rp"]))
    net_rp_str = esc(format_rupiah(estimate["net_rp"]))
    coin_str = esc(_format_int_id(estimate["coin"]))
    eff_rate_str = esc(f"Rp {_format_decimal_id(estimate['effective_rate_rp_per_coin'], 2)}")
    fee_label = "Spread Top-Up" if is_topup else "Biaya Cashout"
    fee_sign = "+" if is_topup else "-"
    round_label = "ke atas (ceil)" if estimate.get("rounding_mode") == "ceil" else "ke bawah (floor)"

    warn_html = ""
    if is_topup and estimate.get("rate_adjusted"):
        warn_html = (
            '<div class="cb-calc-alert cb-calc-alert-warn">'
            f'<strong>Penyesuaian Kelipatan Kurs:</strong> Input <span class="cb-calc-num">{esc(format_rupiah(estimate["input_amount"]))}</span> '
            f'disesuaikan ke kelipatan bawah <span class="cb-calc-num">{esc(format_rupiah(estimate["adjusted_amount"]))}</span> '
            f'(sisa <span class="cb-calc-num">{esc(format_rupiah(estimate["remainder_rp"]))}</span>, '
            f'kelipatan atas <span class="cb-calc-num">{esc(format_rupiah(estimate["nearest_upper_rp"]))}</span>). '
            'Transaksi nyata di Shop wajib tepat kelipatan kurs.'
            '</div>'
        )
    elif (not is_topup) and (not estimate.get("meets_min_cashout", True)):
        warn_html = (
            '<div class="cb-calc-alert cb-calc-alert-warn">'
            f'<strong>Di Bawah Minimum Cashout:</strong> Batas minimum Shop adalah '
            f'<span class="cb-calc-num">{esc(_format_int_id(estimate["min_cashout_coin"]))} Coin</span> '
            f'(kurang <span class="cb-calc-num">{esc(_format_int_id(estimate["shortfall_coin"]))} Coin</span> lagi). '
            'Angka di bawah ini hanya simulasi indikatif.'
            '</div>'
        )

    if is_topup:
        net_kpi_label = "Neto Diterima / Total Bayar"
        net_kpi_val = f"{coin_str} Coin"
        net_row = (
            f'<div class="cb-calc-row"><span>Total debit Rupiah (bruto + spread)</span>'
            f'<span class="cb-calc-row-val">{net_rp_str}</span></div>'
        )
    else:
        net_kpi_label = "Rupiah Neto Diterima"
        net_kpi_val = net_rp_str
        net_row = (
            f'<div class="cb-calc-row"><span>Celeste Coin dicairkan</span>'
            f'<span class="cb-calc-row-val">{coin_str} Coin</span></div>'
        )

    notes_items = "".join(f"<li>{esc(note)}</li>" for note in (estimate.get("rule_notes") or ()))

    return (
        '<div class="cb-calc-panel">'
        '<div class="cb-calc-head">'
        f'<div class="cb-calc-title">{esc(dir_title)}</div>'
        f'<span class="cb-calc-badge">{esc(policy_label)}</span>'
        '</div>'
        f'{warn_html}'
        '<div class="cb-calc-kpi-grid">'
        f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Kurs Aktif</div><div class="cb-calc-kpi-val">{rate_str} / Coin</div></div>'
        f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">Nominal Bruto</div><div class="cb-calc-kpi-val">{gross_str}</div></div>'
        f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">{esc(fee_label)} ({esc(fee_pct)}%)</div><div class="cb-calc-kpi-val">{esc(fee_sign)}{fee_rp_str}</div></div>'
        f'<div class="cb-calc-kpi-card"><div class="cb-calc-kpi-label">{esc(net_kpi_label)}</div><div class="cb-calc-kpi-val">{net_kpi_val}</div></div>'
        '</div>'
        '<div class="cb-calc-rows">'
        f'{net_row}'
        f'<div class="cb-calc-row"><span>Kurs efektif (termasuk biaya)</span><span class="cb-calc-row-val">{eff_rate_str} / Coin</span></div>'
        f'<div class="cb-calc-row"><span>Pembulatan biaya</span><span class="cb-calc-row-val">{esc(round_label)}</span></div>'
        f'<div class="cb-calc-row"><span>Batas minimum Cashout</span><span class="cb-calc-row-val">{esc(_format_int_id(estimate["min_cashout_coin"]))} Coin</span></div>'
        '</div>'
        f'<ul class="cb-calc-notes">{notes_items}</ul>'
        '<div class="cb-calc-disclaimer">'
        'Ini adalah <strong>estimasi kebijakan read-only</strong>. Saldo rekening/Coin, likuiditas pool dan Kas Bank, '
        'serta kuota harian tetap divalidasi saat transaksi nyata di Shop (<code>/work/</code>).'
        '</div>'
        '</div>'
    )


def handle_calc_fx_direction_change(direction: str):
    if direction == "cashout":
        return gr.update(label="Nominal Celeste Coin (bilangan bulat)")
    return gr.update(label="Nominal Rupiah (Rp, kelipatan kurs aktif)")


def handle_calc_shop_fx_estimate(direction: str, raw_amount) -> str:
    try:
        config = _load_active_shop_economy_config()
    except Exception:
        _logger.warning("Gagal membaca kebijakan ekonomi aktif untuk kalkulator kurs.")
        return _render_shop_fx_estimate_html(
            False,
            "Kebijakan ekonomi aktif sementara tidak dapat dibaca. Silakan coba lagi.",
            None,
        )
    try:
        import shop_service

        ok, msg, est = shop_service.quote_shop_policy_estimate(
            direction,
            _coerce_ui_whole_int_for_shop(raw_amount),
            config,
        )
    except Exception:
        _logger.warning("Gagal menghitung estimasi kurs Shop.")
        return _render_shop_fx_estimate_html(
            False,
            "Estimasi kurs tidak dapat diproses saat ini.",
            None,
        )
    return _render_shop_fx_estimate_html(ok, msg, est)


# ═══════════════════════════════════════════════════════════════
# ANTARMUKA CELESTE BANK
# ═══════════════════════════════════════════════════════════════

_BANK_THEME_STYLE = """
html[data-bank-theme] #bank-theme-choice {
    display: inline-flex; align-items: center; gap: .45rem; flex-wrap: wrap;
    max-width: 100%; color: var(--ci-text-secondary); font-size: .84rem; font-weight: 600;
}
html[data-bank-theme] #bank-theme-select {
    max-width: 100%; min-height: 2.25rem; padding: .3rem .55rem;
    background: var(--ci-input-bg); color: var(--ci-text);
    border: 1px solid var(--ci-input-border); border-radius: var(--ci-radius-sm);
}
@media (max-width: 900px) {
    html[data-bank-theme] .ci-topbar .ci-nav-actions { flex: 1 1 100%; min-width: 0; gap: .5rem; }
}
@media (max-width: 520px) {
    html[data-bank-theme] #bank-theme-choice { flex: 1 1 100%; width: 100%; justify-content: space-between; }
    html[data-bank-theme] #bank-theme-select { flex: 1 1 140px; min-width: 0; }
}

/* Tahap 2B: Simulasi & Kalkulator (token --ci-*, tabular-nums di semua mode, responsif <= 900px) */
.cb-calc-panel, .cb-calc-num, .cb-calc-kpi-val, .cb-calc-row-val {
    font-variant-numeric: tabular-nums;
}
.cb-calc-panel {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-md);
    padding: 14px 16px;
    color: var(--ci-text);
    display: flex;
    flex-direction: column;
    gap: 12px;
}
.cb-calc-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
}
.cb-calc-title {
    font-size: 0.96rem;
    font-weight: 800;
    color: var(--ci-text-heading);
}
.cb-calc-badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 10px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 700;
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text);
    border: 1px solid var(--ci-accent-border);
}
.cb-calc-badge-ok {
    background: var(--ci-success-bg);
    color: var(--ci-success-text);
    border-color: var(--ci-success-border);
}
.cb-calc-kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
    gap: 10px;
}
.cb-calc-kpi-card {
    background: var(--ci-surface);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-sm);
    padding: 10px 12px;
    min-width: 0;
}
.cb-calc-kpi-label {
    font-size: 0.74rem;
    font-weight: 700;
    color: var(--ci-text-muted);
    margin-bottom: 4px;
}
.cb-calc-kpi-val {
    font-size: 1.08rem;
    font-weight: 800;
    color: var(--ci-text-heading);
    overflow-wrap: anywhere;
}
.cb-calc-progress-wrap {
    display: flex;
    flex-direction: column;
    gap: 6px;
}
.cb-calc-progress-meta {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    font-size: 0.8rem;
    font-weight: 600;
    color: var(--ci-text-secondary);
    flex-wrap: wrap;
}
.cb-calc-progress-track {
    width: 100%;
    height: 10px;
    border-radius: 999px;
    background: var(--ci-track-bg);
    overflow: hidden;
    border: 1px solid var(--ci-border);
}
.cb-calc-progress-fill {
    height: 100%;
    border-radius: 999px;
    background: var(--ci-accent);
}
.cb-calc-progress-fill-done {
    background: var(--ci-success-text);
}
.cb-calc-rows {
    display: flex;
    flex-direction: column;
    border-top: 1px solid var(--ci-border);
    padding-top: 8px;
    gap: 6px;
}
.cb-calc-row {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    font-size: 0.83rem;
    color: var(--ci-text-secondary);
}
.cb-calc-row-val {
    font-weight: 700;
    color: var(--ci-text-heading);
    text-align: right;
    overflow-wrap: anywhere;
}
.cb-calc-alert {
    padding: 9px 12px;
    border-radius: var(--ci-radius-sm);
    border: 1px solid var(--ci-border);
    font-size: 0.83rem;
    line-height: 1.45;
}
.cb-calc-alert-danger {
    background: var(--ci-danger-bg);
    color: var(--ci-danger-text);
    border-color: var(--ci-danger-border);
}
.cb-calc-alert-warn {
    background: var(--ci-warn-bg);
    color: var(--ci-warn-text);
    border-color: var(--ci-warn-border);
}
.cb-calc-alert-success {
    background: var(--ci-success-bg);
    color: var(--ci-success-text);
    border-color: var(--ci-success-border);
}
.cb-calc-notes {
    margin: 0;
    padding-left: 18px;
    font-size: 0.79rem;
    color: var(--ci-text-secondary);
    line-height: 1.5;
    display: flex;
    flex-direction: column;
    gap: 3px;
}
.cb-calc-disclaimer {
    font-size: 0.78rem;
    color: var(--ci-text-muted);
    background: var(--ci-surface-muted);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-sm);
    padding: 8px 10px;
    line-height: 1.45;
}
@media (max-width: 900px) {
    .cb-calc-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cb-calc-head { flex-direction: column; align-items: flex-start; }
    .cb-calc-row { flex-direction: column; align-items: flex-start; gap: 2px; }
    .cb-calc-row-val { text-align: left; }
}
@media (max-width: 640px) {
    .cb-calc-kpi-grid { grid-template-columns: 1fr; }
}

/* Tahap 2C: Grafik Tren Saldo Nasabah & Kas Bank (token --ci-*, tabular-nums, responsif <= 900px) */
.cb-trend-panel, .cb-trend-num, .cb-trend-kpi-val, .cb-trend-badge, .cb-trend-axis {
    font-variant-numeric: tabular-nums;
}
.cb-trend-panel {
    margin-top: 12px;
    background: var(--ci-surface);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-md);
    padding: 14px 16px;
    color: var(--ci-text);
    display: flex;
    flex-direction: column;
    gap: 12px;
    --cb-trend-stroke: var(--ci-accent);
}
.cb-trend-panel.cb-trend-up {
    --cb-trend-stroke: var(--ci-success-text);
}
.cb-trend-panel.cb-trend-down {
    --cb-trend-stroke: var(--ci-danger-text);
}
.cb-trend-panel.cb-trend-flat {
    --cb-trend-stroke: var(--ci-text-muted);
}
.cb-trend-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 10px;
    flex-wrap: wrap;
}
.cb-trend-title {
    font-size: 0.96rem;
    font-weight: 800;
    color: var(--ci-text-heading);
    line-height: 1.25;
}
.cb-trend-sub {
    font-size: 0.78rem;
    color: var(--ci-text-muted);
    margin-top: 2px;
}
.cb-trend-badge {
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 700;
    white-space: nowrap;
    border: 1px solid var(--ci-border);
    background: var(--ci-surface-muted);
    color: var(--ci-text-secondary);
}
.cb-trend-badge-up {
    background: var(--ci-success-bg);
    color: var(--ci-success-text);
    border-color: var(--ci-success-border);
}
.cb-trend-badge-down {
    background: var(--ci-danger-bg);
    color: var(--ci-danger-text);
    border-color: var(--ci-danger-border);
}
.cb-trend-badge-flat {
    background: var(--ci-accent-soft);
    color: var(--ci-accent-text);
    border-color: var(--ci-accent-border);
}
.cb-trend-chart-wrap {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-sm);
    padding: 10px 12px 8px;
}
.cb-trend-svg {
    display: block;
    width: 100%;
    height: 150px;
    overflow: visible;
}
.cb-trend-grid-line {
    stroke: var(--ci-border);
    stroke-width: 1;
    stroke-dasharray: 4 4;
}
.cb-trend-zero-line {
    stroke: var(--ci-border-strong);
    stroke-width: 1.25;
    stroke-dasharray: 2 3;
}
.cb-trend-area {
    fill: var(--cb-trend-stroke);
    fill-opacity: 0.14;
}
.cb-trend-line {
    fill: none;
    stroke: var(--cb-trend-stroke);
    stroke-width: 2.5;
    stroke-linecap: round;
    stroke-linejoin: round;
}
.cb-trend-line-single {
    stroke-dasharray: 6 6;
    stroke-opacity: 0.55;
}
.cb-trend-dot-start {
    fill: var(--ci-surface);
    stroke: var(--cb-trend-stroke);
    stroke-width: 2;
}
.cb-trend-dot-halo {
    fill: var(--cb-trend-stroke);
    fill-opacity: 0.22;
}
.cb-trend-dot {
    fill: var(--cb-trend-stroke);
    stroke: var(--ci-surface);
    stroke-width: 2;
}
.cb-trend-axis {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-top: 6px;
    font-size: 0.72rem;
    color: var(--ci-text-muted);
}
.cb-trend-axis-mid {
    text-align: center;
}
.cb-trend-kpi-grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 8px;
}
.cb-trend-kpi-card {
    background: var(--ci-surface-subtle);
    border: 1px solid var(--ci-border);
    border-radius: var(--ci-radius-sm);
    padding: 9px 11px;
    min-width: 0;
}
.cb-trend-kpi-label {
    font-size: 0.72rem;
    font-weight: 700;
    color: var(--ci-text-muted);
    margin-bottom: 3px;
}
.cb-trend-kpi-val {
    font-size: 0.98rem;
    font-weight: 800;
    color: var(--ci-text-heading);
    overflow-wrap: anywhere;
}
.cb-trend-empty {
    background: var(--ci-surface-subtle);
    border: 1px dashed var(--ci-border-strong);
    border-radius: var(--ci-radius-sm);
    padding: 16px 12px;
    text-align: center;
    font-size: 0.83rem;
    color: var(--ci-text-secondary);
}
.cb-trend-foot {
    font-size: 0.75rem;
    color: var(--ci-text-muted);
    line-height: 1.4;
}
@media (max-width: 900px) {
    .cb-trend-kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cb-trend-head { flex-direction: column; align-items: flex-start; }
    .cb-trend-svg { height: 132px; }
}
@media (max-width: 640px) {
    .cb-trend-kpi-grid { grid-template-columns: 1fr; }
    .cb-trend-axis { flex-wrap: wrap; }
}
@media (max-width: 520px) {
    .cb-trend-kpi-grid { grid-template-columns: 1fr; }
    .cb-trend-axis { flex-wrap: wrap; }
}

html[data-bank-theme="modern"] {
    --bank-bg: #090e1a; --bank-card: #101828; --bank-raised: #172238;
    --bank-border: #33445e; --bank-accent: #60a5fa; --bank-radius: 12px;
    --bank-text: #ecf4ff; --bank-muted: #b3c4db;
}
html[data-bank-theme="old"] {
    --bank-bg: #211b15; --bank-card: #282018; --bank-raised: #382d20;
    --bank-border: #8f6e3f; --bank-accent: #e9bc7a; --bank-radius: 4px;
    --bank-text: #f8ead3; --bank-muted: #d4bea2;
    --bank-texture: repeating-linear-gradient(0deg, #b68d4c12 0 1px, transparent 1px 5px);
}
html[data-bank-theme="cyberpunk"] {
    --bank-bg: #04070d; --bank-card: #0b111d; --bank-raised: #101828;
    --bank-border: #1e2e44; --bank-accent: #22d3ee; --bank-radius: 2px;
    --bank-text: #e9f7ff; --bank-muted: #a6bdd3;
    --bank-texture: repeating-linear-gradient(90deg, #00d4e60a 0 1px, transparent 1px 32px);
}
html[data-bank-theme="steampunk"] {
    --bank-bg: #0e1012; --bank-card: #1b1c1d; --bank-raised: #29231f;
    --bank-border: #776051; --bank-accent: #d96f32; --bank-radius: 5px;
    --bank-text: #fbebd9; --bank-muted: #cfbfb0;
    --bank-texture: repeating-linear-gradient(0deg, #d8a43e0d 0 1px, transparent 1px 4px);
}
html[data-bank-theme="solarpunk"] {
    --bank-bg: #071713; --bank-card: #0d2922; --bank-raised: #17372c;
    --bank-border: rgba(224,180,76,0.42); --bank-accent: #f3cb6c; --bank-radius: 14px;
    --bank-text: #f0faef; --bank-muted: #bbd8cb;
    --bank-texture: repeating-linear-gradient(60deg, #69d5b211 0 1px, transparent 1px 40px);
}

html[data-bank-theme]:not([data-bank-theme="default"]),
html[data-bank-theme]:not([data-bank-theme="default"]) .gradio-container {
    color-scheme: dark !important;
    --ci-bg: var(--bank-bg); --ci-topbar-bg: var(--bank-card);
    --ci-surface: var(--bank-card); --ci-surface-subtle: var(--bank-bg);
    --ci-surface-elevated: var(--bank-raised); --ci-surface-muted: var(--bank-raised);
    --ci-surface-hover: var(--bank-raised); --ci-row-hover: var(--bank-raised);
    --ci-input-bg: var(--bank-bg); --ci-input-border: var(--bank-border);
    --ci-border: var(--bank-border); --ci-border-strong: var(--bank-border);
    --ci-text: var(--bank-text); --ci-text-heading: var(--bank-text);
    --ci-text-secondary: var(--bank-muted); --ci-text-muted: var(--bank-muted);
    --ci-placeholder: var(--bank-muted); --ci-btn-sec-text: var(--bank-text);
    --ci-btn-sec-bg: var(--bank-card); --ci-btn-sec-hover: var(--bank-raised);
    --ci-btn-sec-border: var(--bank-border); --ci-pw-hover-bg: var(--bank-raised);
    --ci-accent: var(--bank-accent); --ci-accent-hover: var(--bank-accent);
    --ci-accent-text: var(--bank-accent); --ci-accent-border: var(--bank-border);
    --ci-accent-soft: var(--bank-raised); --ci-accent-ring: var(--bank-accent);
    --ci-tab-hover-bg: var(--bank-raised); --ci-tab-active-bg: var(--bank-card);
    --ci-scroll-track: var(--bank-bg); --ci-scroll-thumb: var(--bank-border);
    --ci-scroll-thumb-hover: var(--bank-muted); --ci-track-bg: var(--bank-raised);
    --ci-radius-sm: min(var(--bank-radius), 8px);
    --ci-radius-md: var(--bank-radius); --ci-radius-lg: var(--bank-radius);
    --ci-otp-code-bg: var(--bank-bg); --ci-otp-code-border: var(--bank-border);
    --ci-otp-code-text: var(--bank-accent);
    --ci-success-bg: #12392c; --ci-success-text: #a5efd5; --ci-success-border: #387d64;
    --ci-warn-bg: #3d2e16; --ci-warn-text: #ffe0a2; --ci-warn-strong: #fff0c8; --ci-warn-border: #ba853b;
    --ci-danger-bg: #3b1b22; --ci-danger-text: #ffc4ca; --ci-danger-border: #a5555d;
    --ci-purple-bg: #2d2240; --ci-purple-text: #ddc9fc; --ci-purple-border: #755b9c;
    --ci-shadow-sm: none; --ci-shadow-md: 0 4px 12px #0005;
    --ci-shadow-pop: 0 6px 14px #0007;
    --body-background-fill: var(--bank-bg); --body-text-color: var(--bank-text);
    --body-text-color-subdued: var(--bank-muted);
    --block-background-fill: var(--bank-card); --block-border-color: var(--bank-border);
    --block-radius: var(--bank-radius); --border-color-primary: var(--bank-border);
    --background-fill-primary: var(--bank-card); --background-fill-secondary: var(--bank-raised);
    --input-background-fill: var(--bank-bg); --input-border-color: var(--bank-border);
    --input-placeholder-color: var(--bank-muted); --input-radius: var(--ci-radius-sm);
    --table-even-background-fill: var(--bank-card); --table-odd-background-fill: var(--bank-raised);
    --table-border-color: var(--bank-border); --table-row-focus: var(--bank-raised);
    --slider-color: var(--bank-accent); --link-text-color: var(--bank-accent);
    --link-text-color-visited: var(--bank-accent); --link-text-color-hover: var(--bank-text);
}
html[data-bank-theme]:not([data-bank-theme="default"]),
html[data-bank-theme]:not([data-bank-theme="default"]) body {
    background-color: var(--bank-bg) !important;
    background-image: var(--bank-texture, none) !important;
    background-attachment: scroll !important;
}
html[data-bank-theme]:not([data-bank-theme="default"]) .ci-topbar {
    backdrop-filter: none; -webkit-backdrop-filter: none;
}
html[data-bank-theme]:not([data-bank-theme="default"]) .gradio-container button.primary {
    color: var(--bank-bg) !important;
}
html[data-bank-theme]:not([data-bank-theme="default"]) .cb-shell {
    font-variant-numeric: tabular-nums;
}
html[data-bank-theme]:not([data-bank-theme="default"]) .cb-shell :is(.cb-stat-card, .cb-analytics-card,
    .cb-chart-box, .cb-fx-card, .cb-inv-card, .cb-trf-preview, .cb-otp-card, .cb-mkt-card,
    .cb-calc-panel, .cb-calc-kpi-card, .cb-calc-alert, .cb-calc-disclaimer,
    .cb-trend-panel, .cb-trend-kpi-card, .cb-trend-chart-wrap) {
    border-radius: var(--bank-radius);
}
html[data-bank-theme="old"] :is(.ci-brand-name, .ci-auth-title, .cb-stat-label, .cb-adm-sec-title,
    .cb-chart-title, .cb-analytics-lbl, .cb-calc-title, .cb-calc-kpi-label,
    .cb-trend-title, .cb-trend-kpi-label,
    .prose h1, .prose h2, .prose h3, .prose h4,
    .gradio-container label > span, .label-wrap span) {
    font-family: "Palatino Linotype", "Book Antiqua", Palatino, Georgia, serif;
}
html[data-bank-theme="old"] .ci-topbar { border: 3px double #b68d4c; }
html[data-bank-theme="steampunk"] .ci-topbar { border: 2px solid #d8a43e; }
html[data-bank-theme="steampunk"] .ci-brand-tag { border-color: #3fa38d; color: #a2e4d5 !important; }
html[data-bank-theme="solarpunk"] .ci-topbar { box-shadow: inset 0 1px rgba(255,238,178,0.35); }
html[data-bank-theme="solarpunk"] .ci-brand-tag { color: #81e0c3 !important; }

@media (prefers-reduced-motion: reduce) {
    html[data-bank-theme], html[data-bank-theme] body,
    html[data-bank-theme] .gradio-container *,
    html[data-bank-theme] .gradio-container *::before,
    html[data-bank-theme] .gradio-container *::after {
        transition: none !important; animation-duration: .001ms !important;
        animation-iteration-count: 1 !important; scroll-behavior: auto !important;
    }
}
"""

_BANK_THEME_JS = """
const select = element.querySelector('#bank-theme-select');
const manualToggle = element.querySelector('[data-ci-theme-toggle]');
const root = document.documentElement;
const styleKey = 'celeste_bank_theme_style';
const systemKey = 'celeste_bank_follow_system';
const sharedKey = 'celeste_theme_mode';
const styles = ['default', 'modern', 'old', 'cyberpunk', 'steampunk', 'solarpunk'];
const systemScheme = window.matchMedia('(prefers-color-scheme: dark)');
let followsSystem = false;
let sharedMode = root.getAttribute('data-ci-theme') === 'light' ? 'light' : 'dark';

// Local display changes never write the shared light/dark preference.
function applyBaseMode(mode) {
    const dark = mode === 'dark';
    const background = dark ? '#0b1120' : '#f4f6f9';
    root.setAttribute('data-ci-theme', mode);
    root.style.colorScheme = mode;
    root.style.backgroundColor = background;
    document.body.style.backgroundColor = background;
    for (const node of [root, document.body, element.closest('.gradio-container')]) {
        node?.classList.toggle('dark', dark);
    }
}

function syncSystemMode() {
    if (!followsSystem) return;
    const mode = systemScheme.matches ? 'dark' : 'light';
    if (root.getAttribute('data-ci-theme') !== mode) applyBaseMode(mode);
}

const themeObserver = new MutationObserver(syncSystemMode);

function applyChoice(choice) {
    if (followsSystem) {
        themeObserver.disconnect();
        applyBaseMode(sharedMode);
    }
    followsSystem = choice === 'system';
    const style = styles.includes(choice) ? choice : 'default';
    select.value = followsSystem ? 'system' : style;
    root.setAttribute('data-bank-theme', style);
    if (followsSystem) {
        sharedMode = root.getAttribute('data-ci-theme') === 'light' ? 'light' : 'dark';
        syncSystemMode();
        themeObserver.observe(root, {attributeFilter: ['data-ci-theme']});
    }
}

let initialChoice = 'default';
try {
    const saved = localStorage.getItem(styleKey);
    if (styles.includes(saved)) initialChoice = saved;
    if (saved === 'default' && localStorage.getItem(systemKey) === '1') initialChoice = 'system';
} catch {
    initialChoice = 'default';
}
applyChoice(initialChoice);

select.addEventListener('change', () => {
    applyChoice(select.value);
    try {
        localStorage.setItem(styleKey, root.getAttribute('data-bank-theme'));
        localStorage.setItem(systemKey, followsSystem ? '1' : '0');
    } catch {}
});
manualToggle.addEventListener('click', () => {
    if (!followsSystem) return;
    // Let the existing delegated handler toggle from the currently displayed mode.
    followsSystem = false;
    themeObserver.disconnect();
    select.value = 'default';
    try { localStorage.setItem(systemKey, '0'); } catch {}
});
systemScheme.addEventListener('change', syncSystemMode);
window.addEventListener('storage', (event) => {
    if (event.key === sharedKey && (event.newValue === 'light' || event.newValue === 'dark')) {
        sharedMode = event.newValue;
    }
});
"""

_blocks_kwargs = {"title": "Celeste Bank — Portal Keuangan & Payment Gateway"}
if "theme" not in inspect.signature(gr.mount_gradio_app).parameters:
    _blocks_kwargs["theme"] = BANK_THEME
    _blocks_kwargs["css"] = BANK_CSS
    _blocks_kwargs["js"] = UI_ENHANCE_JS
    _blocks_kwargs["head"] = DARK_MODE_HEAD

with gr.Blocks(**_blocks_kwargs) as bank_demo:
    bank_vault_id_state = gr.BrowserState(
        default_value="",
        storage_key="celeste_bank_vault_id_v1",
        secret=get_bank_browser_state_secret(),
    )
    bank_session_state = gr.State("")
    bank_tab_user_box = gr.Textbox(value="", visible=False, elem_id="ci-tab-user-bank")
    bank_add_acc_open_state = gr.State(False)
    bank_card_revealed_state = gr.State(False)
    fx_idem_state = gr.State("")
    inv_idem_state = gr.State("")

    with gr.Column(elem_classes=["cb-shell"]):
        gr.HTML("""
            <div class="ci-topbar">
                <div class="ci-brand-group">
                    <div class="ci-brand-row">
                        <span class="ci-brand-name">CELESTE BANK</span>
                        <span class="ci-brand-tag">Pihak Ketiga Independen</span>
                    </div>
                    <p class="ci-brand-sub">Layanan rekening independen, kartu debit virtual, transfer antar nasabah, payment gateway, dan otoritas perbankan.</p>
                </div>
                <div class="ci-nav-actions">
                    <button type="button" class="ci-theme-btn" data-ci-theme-toggle aria-label="Beralih ke mode terang">
                        <span class="ci-theme-icon"></span>
                        <span class="ci-theme-label">Mode Terang</span>
                    </button>
                    <label id="bank-theme-choice" for="bank-theme-select">
                        Gaya tampilan
                        <select id="bank-theme-select">
                            <option value="default">Bawaan portal</option>
                            <option value="system">Sistem</option>
                            <option value="modern">Modern</option>
                            <option value="old">Old</option>
                            <option value="cyberpunk">Cyberpunk</option>
                            <option value="steampunk">Steampunk</option>
                            <option value="solarpunk">Solarpunk</option>
                        </select>
                    </label>
                    <a class="ci-nav-link ci-nav-link-outline" href="/work/">Work Hub</a>
                    <a class="ci-nav-link ci-nav-link-outline" href="/app/">AI Studio</a>
                </div>
            </div>
            <div class="ci-notice-banner">
                <span class="ci-notice-banner-text">
                    <strong>SISTEM INDEPENDEN (MODE SIMULASI)</strong> &mdash; Akun Celeste Bank terpisah sepenuhnya dari akun AI Studio (<code>/app/</code>). Jangan memasukkan nomor kartu atau CVV asli.
                </span>
            </div>
        """, head=f"<style>{_BANK_THEME_STYLE}</style>", js_on_load=_BANK_THEME_JS)

        # ═══════════════════════════════════════════════════════
        #  AUTENTIKASI INDEPENDEN (SETUP ADMIN BANK / LOGIN / DAFTAR)
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=True, elem_classes=["ci-auth-wrapper"]) as bank_auth_view:
            with gr.Group(visible=False) as bank_setup_group:
                gr.HTML("""
                    <div class="ci-auth-header">
                        <h2 class="ci-auth-title">Inisialisasi Admin Celeste Bank</h2>
                        <p class="ci-auth-subtitle">Buat akun Admin Bank pertama untuk mengelola tarif pajak, biaya transfer, kas bank, dan otoritas pemblokiran.</p>
                    </div>
                """)
                bank_setup_username = gr.Textbox(label="Username Admin Bank", placeholder="contoh: bankadmin")
                bank_setup_display = gr.Textbox(label="Nama Tampilan (Opsional)", placeholder="Admin Celeste Bank")
                bank_setup_password = gr.Textbox(label="Password (min. 6 karakter)", type="password", placeholder="Minimal 6 karakter")
                bank_setup_confirm = gr.Textbox(label="Konfirmasi Password", type="password", placeholder="Ulangi password")
                bank_setup_btn = gr.Button("Buat Admin Celeste Bank", variant="primary")
                bank_setup_status = gr.Markdown("")

            with gr.Group(visible=True) as bank_login_reg_group:
                gr.HTML("""
                    <div class="ci-auth-header">
                        <h2 class="ci-auth-title">Portal Nasabah Celeste Bank</h2>
                        <p class="ci-auth-subtitle">Gunakan akun Celeste Bank Anda (independen dari akun AI Studio).</p>
                    </div>
                """)
                with gr.Tabs():
                    with gr.TabItem("Masuk"):
                        bank_login_username = gr.Textbox(
                            label="Username atau Nomor Rekening",
                            placeholder="contoh: budi atau 8801-1234-5678",
                        )
                        bank_login_password = gr.Textbox(
                            label="Password",
                            type="password",
                            placeholder="Masukkan password bank",
                        )
                        bank_login_btn = gr.Button("Masuk ke Celeste Bank", variant="primary")
                        bank_login_status = gr.HTML("")

                    with gr.TabItem("Daftar Nasabah Baru"):
                        bank_reg_note_md = gr.Markdown("Buka rekening Celeste Bank baru yang terpisah dari akun AI Studio.")
                        bank_reg_username = gr.Textbox(label="Username Baru", placeholder="3–32 karakter huruf/angka")
                        bank_reg_display = gr.Textbox(label="Nama Pemilik Rekening (Opsional)", placeholder="Nama lengkap / alias")
                        bank_reg_password = gr.Textbox(label="Password (min. 6 karakter)", type="password", placeholder="Minimal 6 karakter")
                        bank_reg_confirm = gr.Textbox(label="Konfirmasi Password", type="password", placeholder="Ulangi password")
                        bank_reg_btn = gr.Button("Buka Rekening Celeste Bank", variant="primary")
                        bank_reg_status = gr.HTML("")

        # ═══════════════════════════════════════════════════════
        #  DASHBOARD NASABAH & ADMIN BANK
        # ═══════════════════════════════════════════════════════
        with gr.Column(visible=False) as bank_app_view:
            with gr.Row(elem_classes=["ci-account-bar"]):
                bank_header_md = gr.Markdown("", scale=2)
                bank_account_switcher_dd = AccountDropdown(
                    label="Akun Aktif",
                    choices=[],
                    value=None,
                    allow_custom_value=False,
                    scale=1,
                    min_width=185,
                    container=False,
                )
                bank_toggle_add_acc_btn = gr.Button("+ Tambah Akun", variant="secondary", scale=0)
                bank_refresh_all_btn = gr.Button("Sinkronkan Data", variant="secondary", scale=0)
                bank_logout_btn = gr.Button("Keluar", variant="secondary", scale=0)
                bank_logout_all_btn = gr.Button("Keluar Semua", variant="secondary", visible=False, scale=0)

            with gr.Column(visible=False, elem_classes=["ci-card", "ci-add-account-panel"]) as bank_add_account_panel:
                gr.Markdown(
                    "#### Tambah atau Daftarkan Akun Bank di Browser Ini\n"
                    "Masuk ke akun lain atau buka rekening nasabah baru tanpa keluar dari akun aktif. "
                    "Daftar akun ini **terpisah** dari AI Studio (`/app/`)."
                )
                with gr.Tabs():
                    with gr.TabItem("Masuk Akun Lain"):
                        with gr.Row():
                            bank_add_username = gr.Textbox(label="Username / No. Rekening", placeholder="Masukkan akun bank lain", min_width=200)
                            bank_add_password = gr.Textbox(label="Password", type="password", placeholder="Masukkan password", min_width=200)
                        with gr.Row():
                            bank_add_submit_btn = gr.Button("Masuk & Tambah Akun", variant="primary", scale=1)
                            bank_add_cancel_btn = gr.Button("Tutup", variant="secondary", scale=0)
                        bank_add_status = gr.Markdown("")

                    with gr.TabItem("Daftar Nasabah Baru"):
                        bank_add_reg_info_md = gr.Markdown("")
                        with gr.Row():
                            bank_add_reg_username = gr.Textbox(label="Username Baru", placeholder="3–32 karakter huruf/angka", min_width=200)
                            bank_add_reg_display = gr.Textbox(label="Nama Pemilik Rekening (Opsional)", placeholder="Nama lengkap / alias", min_width=200)
                        with gr.Row():
                            bank_add_reg_password = gr.Textbox(label="Password (min. 6 karakter)", type="password", placeholder="Minimal 6 karakter", min_width=200)
                            bank_add_reg_confirm = gr.Textbox(label="Konfirmasi Password", type="password", placeholder="Ulangi password", min_width=200)
                        bank_add_reg_switch_cb = gr.Checkbox(label="Langsung beralih ke nasabah baru", value=True)
                        with gr.Row():
                            bank_add_reg_submit_btn = gr.Button("Buka Rekening & Tambahkan", variant="primary", scale=1)
                            bank_add_reg_cancel_btn = gr.Button("Tutup", variant="secondary", scale=0)
                        bank_add_reg_status = gr.Markdown("")

            # ═══════════════════════════════════════════════════
            #  TAMPILAN NASABAH (Kartu, Transfer, Kerja, OTP, Mutasi)
            # ═══════════════════════════════════════════════════
            with gr.Column(visible=False) as bank_customer_view:
                bank_stats_html = gr.HTML("")

                with gr.Tabs():
                    # TAB 1: KARTU & RINGKASAN
                    with gr.TabItem("Kartu & Ringkasan"):
                        with gr.Row(elem_classes=["cb-card-summary-row"]):
                            with gr.Column(scale=1, min_width=340, elem_classes=["ci-card"]):
                                bank_card_html = gr.HTML("")
                                with gr.Row(elem_classes=["cb-card-toggle-wrap"]):
                                    bank_toggle_card_btn = gr.Button(
                                        "Perlihatkan Nomor & CVV",
                                        variant="secondary",
                                        visible=False,
                                    )
                                bank_card_info_md = gr.Markdown("")
                                bank_card_status = gr.HTML("")

                                with gr.Accordion("Aktivasi Kartu Virtual Otomatis", open=True):
                                    demo_holder_input = gr.Textbox(
                                        label="Nama Pemegang Kartu (Opsional)",
                                        placeholder="Kosongkan untuk menggunakan username akun",
                                    )
                                    generate_demo_card_btn = gr.Button("Terbitkan Kartu Virtual Baru", variant="primary")

                                with gr.Accordion("Hubungkan Kartu Simulasi Manual", open=False):
                                    manual_holder_input = gr.Textbox(label="Nama Pemegang Kartu", placeholder="CONTOH: NAMA NASABAH")
                                    bank_card_number_input = gr.Textbox(
                                        label="Nomor Kartu Fiktif (16 digit, wajib diawali 9999)",
                                        placeholder="9999 1234 5678 4321",
                                    )
                                    with gr.Row():
                                        bank_card_expiry_input = gr.Textbox(label="Masa Berlaku (MM/YY)", placeholder="12/29", min_width=140)
                                        bank_card_cvv_input = gr.Textbox(label="CVV Simulasi (3 digit)", placeholder="123", type="password", min_width=140)
                                    link_card_btn = gr.Button("Simpan Kartu Simulasi", variant="secondary")

                            with gr.Column(scale=1, min_width=340, elem_classes=["ci-card"]):
                                gr.Markdown("#### Lima Transaksi Terakhir")
                                recent_empty_html = gr.HTML("")
                                bank_recent_table = gr.Dataframe(
                                    headers=["Waktu", "Tipe", "Keterangan", "Nominal", "Saldo Akhir"],
                                    datatype=["str", "str", "str", "str", "str"],
                                    interactive=False,
                                    label="Mutasi Terbaru",
                                    wrap=True,
                                    elem_classes=["ci-wide-table"],
                                )

                    # TAB 2: TRANSFER ANTAR NASABAH (P2P)
                    with gr.TabItem("Transfer Antar Nasabah"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Kirim Dana ke Sesama Nasabah Celeste Bank")
                            bank_transfer_policy_md = gr.Markdown("")
                            with gr.Row():
                                transfer_recipient_input = gr.Textbox(
                                    label="Username atau Nomor Rekening Tujuan",
                                    placeholder="contoh: admin_studio atau 8801-1234-5678",
                                    min_width=240,
                                )
                                transfer_amount_input = gr.Number(
                                    value=10_000,
                                    minimum=1,
                                    label="Nominal Transfer (Rp)",
                                    min_width=200,
                                )
                            transfer_note_input = gr.Textbox(
                                label="Berita / Catatan Transfer (Opsional)",
                                placeholder="Contoh: Bayar patungan / kirim saldo",
                            )
                            bank_transfer_preview_html = gr.HTML(_render_transfer_preview_html(None))
                            transfer_confirm_cb = gr.Checkbox(
                                value=False,
                                label="Saya telah memeriksa rekening tujuan, nominal, pajak & biaya transfer di atas",
                                elem_classes=["ci-confirm-check"],
                            )
                            transfer_submit_btn = gr.Button("Kirim Transfer Sekarang", variant="primary", interactive=False)
                            transfer_idem_key = gr.Textbox(visible=False)
                            bank_transfer_status = gr.HTML("")

                    # TAB 3: DEPOSIT & SETOR TUNAI SIMULASI
                    with gr.TabItem("Deposit & Setor Tunai"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Deposit Saldo Simulasi\n"
                                "Tambahkan dana simulasi langsung ke rekening virtual Anda untuk menguji transfer antar nasabah maupun pembayaran langganan."
                            )
                            gr.HTML(
                                '<div class="cb-split-callout" style="margin:6px 0 10px 0;">'
                                '<strong>Mode Simulasi &mdash; Tidak Mengurangi Kas Bank (<code>treasury</code>):</strong> '
                                'Fitur ini mencetak saldo uji coba secara terpisah dari transaksi <em>double-entry</em> '
                                'dan dicatat sebagai <code>DEPOSIT</code> (bukan pendapatan kerja).'
                                '</div>'
                            )
                            with gr.Row():
                                deposit_amount_input = gr.Number(value=50_000, minimum=1, label="Nominal Deposit (Rp)", min_width=220)
                                deposit_note_input = gr.Textbox(label="Catatan Transaksi (Opsional)", placeholder="Contoh: Top up simulasi (tidak mempengaruhi Kas Bank)", min_width=260)
                            with gr.Row():
                                deposit_preset_25k_btn = gr.Button("Set Rp 25.000", variant="secondary")
                                deposit_preset_50k_btn = gr.Button("Set Rp 50.000", variant="secondary")
                                deposit_preset_100k_btn = gr.Button("Set Rp 100.000", variant="secondary")
                            deposit_btn = gr.Button("Tambahkan Saldo ke Rekening", variant="primary")
                            bank_deposit_status = gr.HTML("")

                        gr.HTML("""
                            <div class="ci-notice-banner" style="margin-top: 12px;">
                                <span class="ci-notice-banner-text">
                                    <strong>Mencari Misi Kerja, Kuis, Kurasi Prompt &amp; Slot Mini?</strong> &mdash;
                                    Portal Kerja kini dipisahkan ke halaman mandiri
                                    <strong>Celeste Work Hub</strong> (<code>/work/</code>).
                                    Cukup verifikasi dengan Kartu Debit Virtual Anda dari Tab <em>Kartu &amp; Ringkasan</em>.
                                    <a href="/work/" style="margin-left:8px;font-weight:700;text-decoration:underline;">Buka Celeste Work Hub &rarr;</a>
                                </span>
                            </div>
                        """)

                    # TAB 4: KOTAK MASUK OTP
                    with gr.TabItem("Kotak Masuk OTP"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### Kotak Masuk Kode Verifikasi (OTP)\n"
                                "Setiap pembayaran merchant melalui kartu Celeste Bank Anda akan mengirimkan kode OTP 6 digit ke halaman ini."
                            )
                            with gr.Row():
                                otp_refresh_btn = gr.Button("Perbarui Kotak Masuk", variant="secondary", scale=1)
                                otp_test_btn = gr.Button("Kirim OTP Uji Coba", variant="secondary", scale=1)
                            bank_otp_status = gr.HTML("")
                            bank_otp_html = gr.HTML("")

                    # TAB 5: MUTASI REKENING
                    with gr.TabItem("Mutasi Rekening"):
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Riwayat Mutasi Rekening")
                            with gr.Row():
                                mut_search_input = gr.Textbox(
                                    label="Filter Keterangan, Tipe, atau Tanggal",
                                    placeholder="Contoh: GAJI, PAYROLL_SALARY, DEPOSIT, PAYMENT, TRANSFER, SETTLEMENT, TERM_DEPOSIT...",
                                    scale=3,
                                    min_width=240,
                                )
                                mut_refresh_btn = gr.Button("Perbarui Mutasi", variant="secondary", scale=1)
                            mutations_empty_html = gr.HTML("")
                            bank_mutations_table = gr.Dataframe(
                                headers=["Waktu", "Tipe", "Keterangan", "Nominal", "Saldo Akhir"],
                                datatype=["str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Daftar Mutasi Lengkap",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB DEPOSITO BERJANGKA (NASABAH — Pilihan 2C-3, di luar AUTH_OUTPUT_COUNT = 71)
                    with gr.TabItem("Deposito Berjangka") as customer_td_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Deposito Berjangka (Term Deposit)", scale=3)
                                cust_td_reload_btn = gr.Button("Muat Ulang", variant="secondary", scale=0)
                            cust_td_rules_html = gr.HTML(
                                render_customer_term_deposit_rules_html(DEFAULT_TERM_DEPOSIT_CONFIG)
                            )

                            with gr.Accordion("Buka Kontrak Deposito Baru", open=True):
                                with gr.Row():
                                    cust_td_principal_input = gr.Number(
                                        value=DEFAULT_MIN_PRINCIPAL_RP,
                                        minimum=1,
                                        precision=0,
                                        label="Nominal Pokok Deposito (Rp)",
                                        scale=2,
                                    )
                                    cust_td_tenor_dd = gr.Dropdown(
                                        choices=_td_tenor_choices(DEFAULT_TERM_DEPOSIT_CONFIG),
                                        value=30,
                                        allow_custom_value=False,
                                        label="Pilih Tenor & Bunga p.a.",
                                        scale=2,
                                    )
                                cust_td_preview_html = gr.HTML(
                                    render_customer_term_deposit_preview_html(
                                        DEFAULT_MIN_PRINCIPAL_RP,
                                        30,
                                        DEFAULT_TERM_DEPOSIT_CONFIG,
                                    )
                                )
                                cust_td_open_btn = gr.Button("Buka Deposito Berjangka", variant="primary")

                            with gr.Accordion("Daftar Kontrak & Pencairan Deposito", open=True):
                                cust_td_status_html = gr.HTML("")
                                cust_td_contracts_empty_html = gr.HTML("")
                                cust_td_contracts_table = gr.Dataframe(
                                    headers=TERM_DEPOSIT_CUSTOMER_HEADERS,
                                    datatype=["str"] * len(TERM_DEPOSIT_CUSTOMER_HEADERS),
                                    interactive=False,
                                    label="Kontrak Deposito Berjangka Anda",
                                    wrap=True,
                                    elem_classes=["ci-wide-table"],
                                )
                                cust_td_select_dd = gr.Dropdown(
                                    choices=[],
                                    value=None,
                                    allow_custom_value=False,
                                    label="Pilih Kontrak Terbuka (Aktif / Jatuh Tempo)",
                                )
                                cust_td_early_warn_md = gr.Markdown(
                                    _td_early_break_warning_md(DEFAULT_TERM_DEPOSIT_CONFIG)
                                )
                                cust_td_early_confirm_cb = gr.Checkbox(
                                    value=False,
                                    label="Saya memahami pencairan dini menghanguskan bunga (0%) dan mengikuti penalti kontrak",
                                    elem_classes=["ci-confirm-check"],
                                )
                                with gr.Row():
                                    cust_td_settle_btn = gr.Button("Cairkan (Jatuh Tempo)", variant="primary")
                                    cust_td_break_btn = gr.Button("Cairkan Dini", variant="stop")

                    # TAB SIMULASI & KALKULATOR (SEMUA TIER — Tahap 2B, read-only & di luar AUTH_OUTPUT_COUNT = 71)
                    with gr.TabItem("Simulasi & Kalkulator") as customer_calc_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### A. Kalkulator Setoran Berkala\n"
                                "Rencanakan setoran rutin untuk mencapai target tabungan Anda. "
                                "Kalkulasi bersifat simulasi lokal dan tidak memodifikasi saldo maupun ledger."
                            )
                            with gr.Row():
                                calc_dep_initial_input = gr.Number(
                                    value=0,
                                    minimum=0,
                                    precision=0,
                                    label="Saldo Awal (Rp, opsional >= 0)",
                                    min_width=220,
                                )
                                calc_dep_target_input = gr.Number(
                                    value=1_000_000,
                                    minimum=1,
                                    precision=0,
                                    label="Target Nominal (Rp, > 0)",
                                    min_width=220,
                                )
                            with gr.Row():
                                calc_dep_mode_radio = gr.Radio(
                                    choices=[
                                        ("Hitung Setoran per Periode", "target_period"),
                                        ("Hitung Estimasi Waktu Capai", "estimate_time"),
                                    ],
                                    value="target_period",
                                    label="Mode Perhitungan",
                                    scale=2,
                                )
                                calc_dep_unit_radio = gr.Radio(
                                    choices=[
                                        ("Minggu", "minggu"),
                                        ("Bulan", "bulan"),
                                    ],
                                    value="bulan",
                                    label="Satuan Periode",
                                    scale=1,
                                )
                            with gr.Row():
                                calc_dep_period_input = gr.Number(
                                    value=6,
                                    minimum=1,
                                    precision=0,
                                    label="Tenggat Waktu (jumlah minggu/bulan)",
                                    visible=True,
                                    min_width=220,
                                )
                                calc_dep_routine_input = gr.Number(
                                    value=200_000,
                                    minimum=1,
                                    precision=0,
                                    label="Setoran Rutin per Periode (Rp)",
                                    visible=False,
                                    min_width=220,
                                )
                            calc_dep_submit_btn = gr.Button("Hitung Setoran Berkala", variant="primary")
                            calc_dep_result_html = gr.HTML(
                                '<div class="cb-calc-panel">'
                                '<div class="cb-calc-head">'
                                '<div class="cb-calc-title">Hasil Kalkulasi Setoran Berkala</div>'
                                '<span class="cb-calc-badge">Simulasi Lokal</span>'
                                '</div>'
                                '<div class="cb-calc-disclaimer">'
                                'Isi saldo awal, target nominal, dan parameter periode, lalu klik '
                                '<strong>Hitung Setoran Berkala</strong>.'
                                '</div>'
                                '</div>'
                            )

                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown(
                                "### B. Estimasi Kurs Rupiah \u2194 Celeste Coin (Read-Only)\n"
                                "Pratinjau estimasi konversi berdasarkan kebijakan aktif ekonomi Shop "
                                "tanpa mengambil lock atau menyentuh ledger."
                            )
                            with gr.Row():
                                calc_fx_direction_radio = gr.Radio(
                                    choices=[
                                        ("Top-Up: Rupiah -> Coin", "topup"),
                                        ("Cashout: Coin -> Rupiah", "cashout"),
                                    ],
                                    value="topup",
                                    label="Arah Konversi",
                                    scale=2,
                                )
                                calc_fx_amount_input = gr.Number(
                                    value=100_000,
                                    minimum=1,
                                    precision=0,
                                    label="Nominal Rupiah (Rp, kelipatan kurs aktif)",
                                    scale=2,
                                    min_width=220,
                                )
                            with gr.Row():
                                calc_fx_submit_btn = gr.Button("Hitung Estimasi", variant="primary", scale=2)
                                calc_fx_refresh_btn = gr.Button("Perbarui Kebijakan", variant="secondary", scale=1)
                            calc_fx_result_html = gr.HTML(_render_shop_fx_placeholder_html())

                    # TAB 6: ANALITIK KEUANGAN (PREMIUM & PRIORITY)
                    with gr.TabItem("Analitik Keuangan"):
                        analytics_locked_html = gr.HTML("", visible=True)
                        with gr.Column(visible=False, elem_classes=["ci-card"]) as analytics_content_group:
                            with gr.Row():
                                gr.Markdown("### Analitik Keuangan & Arus Kas", scale=2)
                                analytics_month_dd = gr.Dropdown(choices=[], value=None, allow_custom_value=False, label="Periode", scale=1, min_width=180)
                                analytics_refresh_btn = gr.Button("Perbarui Analitik", variant="secondary", scale=0)
                            analytics_report_html = gr.HTML("")
                            analytics_table = gr.Dataframe(
                                headers=["Arus", "Kategori", "Nominal", "Catatan Audit"],
                                datatype=["str", "str", "str", "str"],
                                interactive=False,
                                label="Rincian Kategori Transaksi (Pajak & Biaya Admin Terpisah)",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB 7: TARGET TABUNGAN (PREMIUM & PRIORITY)
                    with gr.TabItem("Target Tabungan"):
                        goals_locked_html = gr.HTML("", visible=True)
                        with gr.Column(visible=False, elem_classes=["ci-card"]) as goals_content_group:
                            gr.Markdown(
                                "### Target Tabungan (*Savings Goals*)\n"
                                "Alokasikan dana sebagai **earmark virtual** tanpa mengurangi saldo utama (`balance_rp`) maupun rata-rata 30 hari."
                            )
                            goals_summary_html = gr.HTML("")
                            goals_cards_html = gr.HTML("")

                            with gr.Accordion("Buat Target Tabungan Baru", open=True):
                                with gr.Row():
                                    goal_new_name = gr.Textbox(label="Nama Target", placeholder="Contoh: Dana Darurat / Laptop Baru", scale=2)
                                    goal_new_target = gr.Number(value=5_000_000, minimum=1_000, label="Nominal Target (Rp)", scale=1)
                                    goal_new_deadline = gr.Textbox(label="Tenggat (YYYY-MM-DD, Opsional)", placeholder="2027-06-30", scale=1)
                                goal_new_note = gr.Textbox(label="Catatan (Opsional)", placeholder="Rencana tabungan bulanan")
                                goal_create_btn = gr.Button("+ Buat Target Tabungan", variant="primary")

                            with gr.Accordion("Alokasi / Tarik Dana Virtual", open=True):
                                goals_alloc_empty_html = gr.HTML("")
                                with gr.Row():
                                    goals_select_dd = gr.Dropdown(choices=[], value=None, allow_custom_value=False, label="Pilih Target", scale=2)
                                    goal_alloc_amount = gr.Number(value=500_000, minimum=1, label="Nominal Alokasi / Tarik (Rp)", scale=1)
                                with gr.Row():
                                    goal_alloc_btn = gr.Button("+ Alokasikan ke Target", variant="primary")
                                    goal_withdraw_btn = gr.Button("- Tarik ke Saldo Bebas", variant="secondary")

                            with gr.Accordion("Edit atau Hapus Target", open=False):
                                goals_edit_dd = gr.Dropdown(choices=[], value=None, allow_custom_value=False, label="Pilih Target untuk Edit / Hapus")
                                with gr.Row():
                                    goal_edit_name = gr.Textbox(label="Nama Baru", scale=2)
                                    goal_edit_target = gr.Number(value=5_000_000, minimum=1_000, label="Nominal Target Baru (Rp)", scale=1)
                                    goal_edit_deadline = gr.Textbox(label="Tenggat Baru (YYYY-MM-DD)", scale=1)
                                goal_edit_note = gr.Textbox(label="Catatan Baru (Opsional)")
                                goal_delete_confirm_cb = gr.Checkbox(
                                    value=False,
                                    label="Saya yakin ingin menghapus target tabungan yang dipilih",
                                    elem_classes=["ci-confirm-check"],
                                )
                                with gr.Row():
                                    goal_update_btn = gr.Button("Simpan Perubahan Target", variant="secondary")
                                    goal_delete_btn = gr.Button("Hapus Target", variant="stop", interactive=False)
                            goals_status_md = gr.HTML("")

                    # TAB 8: LAPORAN BULANAN (PREMIUM & PRIORITY)
                    with gr.TabItem("Laporan Bulanan"):
                        stmt_locked_html = gr.HTML("", visible=True)
                        with gr.Column(visible=False, elem_classes=["ci-card"]) as stmt_content_group:
                            with gr.Row():
                                gr.Markdown("### Laporan Bulanan (e-Statement)", scale=2)
                                stmt_month_dd = gr.Dropdown(choices=[], value=None, allow_custom_value=False, label="Periode Bulan", scale=1, min_width=180)
                                stmt_refresh_btn = gr.Button("Muat Laporan", variant="secondary", scale=0)
                            stmt_summary_html = gr.HTML("")
                            with gr.Row():
                                stmt_dl_html_btn = gr.DownloadButton("Unduh e-Statement HTML (Siap Cetak / PDF)", variant="primary", visible=False)
                                stmt_dl_csv_btn = gr.DownloadButton("Unduh CSV (Excel)", variant="secondary", visible=False)
                            stmt_status_md = gr.HTML("")
                            stmt_empty_html = gr.HTML("")
                            stmt_table = gr.Dataframe(
                                headers=["Waktu", "Tipe", "Keterangan", "Nominal", "Saldo Akhir"],
                                datatype=["str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Rincian Mutasi Periode Bulanan",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB 9: PRIORITY LOUNGE (5 FITUR EKSKLUSIF PRIORITY)
                    with gr.TabItem("Priority Lounge"):
                        prio_locked_html = gr.HTML("", visible=True)
                        with gr.Column(visible=False, elem_classes=["ci-card"]) as prio_content_group:
                            with gr.Tabs():
                                with gr.TabItem("Wealth Dashboard"):
                                    with gr.Row():
                                        gr.Markdown("### Ringkasan Total Aset (AUM)", scale=3)
                                        wealth_refresh_btn = gr.Button("Perbarui Wealth", variant="secondary", scale=0)
                                    wealth_summary_html = gr.HTML("")

                                with gr.TabItem("Multi-Currency Wallet"):
                                    gr.Markdown("### Dompet Multi-Mata Uang Virtual (Kurs Referensi Dinamis)")
                                    fx_wallets_html = gr.HTML("")
                                    with gr.Row():
                                        fx_currency_dd = gr.Dropdown(
                                            choices=_fx_dropdown_choices(DEFAULT_TIER_CONFIG),
                                            value="USD",
                                            label="Mata Uang",
                                            scale=2,
                                        )
                                        fx_direction_radio = gr.Radio(
                                            choices=["IDR → Valas", "Valas → IDR"],
                                            value="IDR → Valas",
                                            label="Arah Konversi",
                                            scale=2,
                                        )
                                        fx_amount_input = gr.Number(value=1_000_000, minimum=1, label="Nominal (IDR / Unit Valas)", scale=1)
                                    fx_convert_btn = gr.Button("Tukar Saldo Sekarang", variant="primary")
                                    fx_status_md = gr.HTML("")
                                    fx_empty_html = gr.HTML("")
                                    fx_tx_table = gr.Dataframe(
                                        headers=["Waktu", "ID", "Arah", "Kurs", "Nominal IDR", "Perubahan FX"],
                                        datatype=["str", "str", "str", "str", "str", "str"],
                                        interactive=False,
                                        label="Riwayat Konversi Multi-Currency",
                                        wrap=True,
                                        elem_classes=["ci-wide-table"],
                                    )

                                with gr.TabItem("Investment Simulator"):
                                    gr.Markdown("### Simulator Portofolio Investasi Virtual")
                                    inv_summary_html = gr.HTML("")
                                    with gr.Row():
                                        inv_code_dd = gr.Dropdown(
                                            choices=[(f"{k} — {v['name']} ({v['risk']})", k) for k, v in INVESTMENT_INSTRUMENTS.items()],
                                            value="RDPU",
                                            label="Pilih Instrumen",
                                            scale=2,
                                        )
                                        inv_buy_amt_input = gr.Number(value=1_000_000, minimum=10_000, label="Nominal Beli (Rp)", scale=1)
                                        inv_buy_btn = gr.Button("Beli Unit", variant="primary", scale=0)
                                    inv_sell_all_confirm_cb = gr.Checkbox(
                                        value=False,
                                        label="Saya yakin ingin menjual seluruh unit instrumen yang dipilih",
                                        elem_classes=["ci-confirm-check"],
                                    )
                                    with gr.Row():
                                        inv_sell_units_input = gr.Number(value=10, minimum=0.0001, label="Jumlah Unit Jual", scale=2)
                                        inv_sell_btn = gr.Button("Jual Unit", variant="secondary", scale=1)
                                        inv_sell_all_btn = gr.Button("Jual Semua Unit", variant="stop", interactive=False, scale=1)
                                    inv_status_md = gr.HTML("")
                                    inv_holdings_table = gr.Dataframe(
                                        headers=["Kode", "Instrumen", "Unit", "Avg Cost", "NAV Kini", "Nilai Pasar", "P/L Harian", "Unrealized P/L"],
                                        datatype=["str"] * 8,
                                        interactive=False,
                                        label="Kepemilikan Portofolio",
                                        wrap=True,
                                        elem_classes=["ci-wide-table"],
                                    )
                                    inv_empty_html = gr.HTML("")
                                    inv_tx_table = gr.Dataframe(
                                        headers=["Waktu", "Aksi", "Kode", "Unit", "NAV", "Nilai IDR", "Realized P/L"],
                                        datatype=["str"] * 7,
                                        interactive=False,
                                        label="Riwayat Transaksi Investasi",
                                        wrap=True,
                                        elem_classes=["ci-wide-table"],
                                    )

                                with gr.TabItem("Personal Advisor"):
                                    with gr.Row():
                                        gr.Markdown("### Personal Banking Advisor (Analisis Otomatis)", scale=3)
                                        advisor_refresh_btn = gr.Button("Analisis Ulang", variant="secondary", scale=0)
                                    advisor_report_html = gr.HTML("")

                                with gr.TabItem("Advanced Reports"):
                                    gr.Markdown("### Laporan Keuangan Lanjutan (*Custom Date Range*)")
                                    with gr.Row():
                                        adv_start_input = gr.Textbox(label="Tanggal Mulai (YYYY-MM-DD)", scale=1)
                                        adv_end_input = gr.Textbox(label="Tanggal Akhir (YYYY-MM-DD)", scale=1)
                                        adv_refresh_btn = gr.Button("Muat Laporan Lanjutan", variant="primary", scale=0)
                                    adv_summary_html = gr.HTML("")
                                    with gr.Row():
                                        adv_dl_html_btn = gr.DownloadButton("Unduh Laporan HTML (PDF)", variant="primary", visible=False)
                                        adv_dl_csv_btn = gr.DownloadButton("Unduh Laporan CSV (Excel)", variant="secondary", visible=False)
                                    adv_status_md = gr.HTML("")
                                    adv_table = gr.Dataframe(
                                        headers=["Kelompok", "Indikator", "Nilai", "Keterangan"],
                                        datatype=["str", "str", "str", "str"],
                                        interactive=False,
                                        label="Ringkasan Terpadu (Arus Kas, Benefit vs Pajak/Biaya, Portofolio)",
                                        wrap=True,
                                        elem_classes=["ci-wide-table"],
                                    )

            # ═══════════════════════════════════════════════════
            #  TAMPILAN ADMIN BANK (Khusus Kas Bank & Otoritas Bank)
            # ═══════════════════════════════════════════════════
            with gr.Column(visible=False) as bank_admin_view:
                bank_admin_stats_html = gr.HTML("")

                with gr.Tabs():
                    # TAB ADMIN 1: KAS BANK (Read-Only Audit Ledger)
                    with gr.TabItem("Kas Bank"):
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Kas Bank (Treasury) — Pendapatan Pajak & Biaya", scale=3)
                                auth_treasury_refresh_btn = gr.Button("Perbarui Kas Bank", variant="secondary", scale=0)
                            auth_treasury_md = gr.Markdown("")
                            auth_treasury_search = gr.Textbox(
                                label="Filter Keterangan, Tipe, atau Tanggal Mutasi Kas",
                                placeholder="Contoh: PAJAK_LANGGANAN, PAYROLL_TAX, CENTRAL_BANK_LOAN_IN, CENTRAL_BANK_INTEREST, CENTRAL_BANK_REPAYMENT, MONTHLY_ADMIN_FEE, CASHBACK, CASHBACK_REVERSAL, BIAYA_TRANSFER, PAJAK_TRANSFER, REFUND_PAJAK, SHOP_TOPUP, SHOP_TOPUP_SPREAD, SHOP_CASHOUT, SHOP_CASHOUT_FEE, FX_CONVERT_OUT, FX_CONVERT_IN, FX_SPREAD, INVEST_BUY, INVEST_SELL, INVEST_FEE, TERM_DEPOSIT_OPEN, TERM_DEPOSIT_MATURE_PRINCIPAL, TERM_DEPOSIT_INTEREST, TERM_DEPOSIT_BREAK_EARLY, TERM_DEPOSIT_PENALTY...",
                            )
                            treasury_empty_html = gr.HTML("")
                            auth_treasury_table = gr.Dataframe(
                                headers=["Waktu", "Tipe", "Keterangan", "Nominal", "Saldo Kas Akhir"],
                                datatype=["str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Mutasi Kas Bank (Treasury — Read-Only)",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB ADMIN 2: OTORITAS BANK
                    with gr.TabItem("Otoritas Bank") as admin_authority_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Panel Otoritas Celeste Bank (Khusus Admin Bank)", scale=3)
                                auth_refresh_btn = gr.Button("Perbarui Data Otoritas", variant="secondary", scale=0)

                        with gr.Accordion("Pengaturan Tarif Pajak, Biaya Transfer & Pendaftaran", open=True):
                            with gr.Row():
                                auth_sub_tax_input = gr.Number(
                                    value=11.0, minimum=0, maximum=50, step=0.5,
                                    label="Pajak Pembayaran Langganan — Ditanggung Pembeli (%)",
                                )
                                auth_trf_fee_input = gr.Number(
                                    value=2500, minimum=0, precision=0,
                                    label="Biaya Admin Transfer P2P (Rp)",
                                )
                                auth_trf_tax_input = gr.Number(
                                    value=0.0, minimum=0, maximum=50, step=0.5,
                                    label="Pajak Transfer P2P (%)",
                                )
                            auth_allow_reg_cb = gr.Checkbox(value=True, label="Izinkan pendaftaran nasabah baru")
                            auth_save_settings_btn = gr.Button("Simpan Kebijakan Bank", variant="primary")

                        with gr.Accordion("Daftar Nasabah & Otoritas Pemblokiran Akun", open=True):
                            accounts_empty_html = gr.HTML("")
                            auth_accounts_table = gr.Dataframe(
                                headers=["Username", "No. Rekening", "Role", "Tier", "Saldo", "Kartu", "Status"],
                                datatype=["str", "str", "str", "str", "str", "str", "str"],
                                interactive=False,
                                label="Seluruh Rekening Nasabah Celeste Bank",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )
                            with gr.Row():
                                auth_target_dd = AccountDropdown(
                                    choices=[], value=None, allow_custom_value=False,
                                    label="Pilih Rekening Nasabah",
                                    scale=2,
                                )
                                auth_block_reason_input = gr.Textbox(
                                    label="Alasan Pemblokiran (Opsional)",
                                    placeholder="Contoh: Aktivitas mencurigakan / permintaan kepatuhan",
                                    scale=2,
                                )
                            auth_block_confirm_cb = gr.Checkbox(
                                value=False,
                                label="Saya yakin ingin memblokir rekening nasabah yang dipilih",
                                elem_classes=["ci-confirm-check"],
                            )
                            with gr.Row():
                                auth_block_btn = gr.Button("Blokir Rekening", variant="stop", interactive=False)
                                auth_unblock_btn = gr.Button("Buka Blokir Rekening", variant="secondary")
                        with gr.Accordion("Simulasi Tanggal & Arah Pasar (Khusus Admin Bank)", open=True):
                            admin_market_monitor_html = gr.HTML("")
                            with gr.Row():
                                admin_sim_target_dd = AccountDropdown(
                                    choices=[("Semua Nasabah", "__ALL__")],
                                    value="__ALL__",
                                    allow_custom_value=False,
                                    label="Target Portofolio Nasabah",
                                    scale=2,
                                )
                                admin_sim_days_input = gr.Number(
                                    value=1,
                                    minimum=1,
                                    maximum=30,
                                    precision=0,
                                    label="Jumlah Hari Maju (1–30)",
                                    scale=1,
                                )
                            with gr.Row(elem_classes=["cb-mkt-btn-row"]):
                                admin_sim_plus1_btn = gr.Button("+1 Hari", variant="secondary", elem_classes=["cb-mkt-btn"])
                                admin_sim_plus7_btn = gr.Button("+7 Hari", variant="secondary", elem_classes=["cb-mkt-btn"])
                                admin_sim_next_btn = gr.Button("+N Hari (Kustom)", variant="primary", elem_classes=["cb-mkt-btn", "cb-mkt-btn-primary"])
                                admin_sim_reset_btn = gr.Button("Reset Hari Ini", variant="secondary", elem_classes=["cb-mkt-btn", "cb-mkt-btn-reset"])
                            admin_sim_status_md = gr.HTML("")
                        auth_status_md = gr.HTML("")

                    # TAB ADMIN 3 (Tahap 5A): AUDIT TRANSAKSI — pajak, biaya admin, cashback terpisah
                    with gr.TabItem("Audit Transaksi") as admin_audit_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Audit Transaksi — Pajak, Biaya Administrasi & Cashback", scale=3)
                                audit_refresh_btn = gr.Button("Perbarui Audit", variant="secondary", scale=0)
                            audit_totals_md = gr.Markdown("")
                            audit_search = gr.Textbox(
                                label="Filter ID, Nasabah, Tier, Jenis, atau Status",
                                placeholder="Contoh: priority, alice, TRANSFER, Gratis, REFUNDED...",
                            )
                            audit_empty_html = gr.HTML("")
                            audit_table = gr.Dataframe(
                                headers=AUDIT_HEADERS,
                                datatype=["str"] * len(AUDIT_HEADERS),
                                interactive=False,
                                label="Riwayat Transaksi (Pajak | Biaya Administrasi atau Gratis - Kuota Tier | Cashback)",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB ADMIN 4 (Tahap 5A): OVERRIDE TIER MANUAL + LOG AUDIT
                    with gr.TabItem("Override Tier") as admin_override_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            gr.Markdown("### Override Tier Nasabah (Manual)")
                            gr.Markdown(
                                "Ubah tier nasabah secara manual. Pilih **kunci tier sementara** agar tidak tertimpa evaluasi "
                                "otomatis 30 hari, atau berlaku **hanya sampai evaluasi berikutnya**. "
                                "Setiap tindakan tercatat di log audit."
                            )
                            ovr_status_md = gr.HTML("")
                            with gr.Row():
                                ovr_target_dd = AccountDropdown(
                                    choices=[], value=None, allow_custom_value=False,
                                    label="Pilih Nasabah", scale=3,
                                )
                                ovr_tier_radio = gr.Radio(
                                    choices=TIER_CHOICES, value="premium", label="Tier Tujuan", scale=2,
                                )
                            with gr.Row():
                                ovr_mode_radio = gr.Radio(
                                    choices=OVERRIDE_MODE_CHOICES, value="lock", label="Mode Override", scale=3,
                                )
                                ovr_days_input = gr.Number(
                                    value=90, minimum=1, maximum=365, precision=0,
                                    label="Durasi Kunci (hari, mode kunci)", scale=1,
                                )
                            ovr_reason_input = gr.Textbox(
                                label="Alasan Singkat (wajib, untuk audit)",
                                placeholder="Contoh: Kompensasi gangguan layanan / program loyalitas",
                                max_lines=2,
                            )
                            with gr.Row():
                                ovr_apply_btn = gr.Button("Terapkan Override Tier", variant="primary")
                                ovr_release_btn = gr.Button("Lepas Override Aktif", variant="secondary")
                        with gr.Accordion("Log Audit Override Tier", open=True):
                            ovr_empty_html = gr.HTML("")
                            ovr_log_table = gr.Dataframe(
                                headers=OVERRIDE_LOG_HEADERS,
                                datatype=["str"] * len(OVERRIDE_LOG_HEADERS),
                                interactive=False,
                                label="Waktu • Admin • Tier Lama → Tier Baru • Alasan",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB ADMIN 5 (Tahap 5B): PENGATURAN PARAMETER TIER DINAMIS (NO-CODE CONFIG)
                    with gr.TabItem("Pengaturan Tier") as admin_tier_cfg_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Pengaturan Parameter Tier Dinamis (No-Code Config)", scale=3)
                                cfg_reload_btn = gr.Button("Muat Ulang", variant="secondary", scale=0)
                            cfg_summary_md = gr.Markdown(render_tier_config_summary_md(DEFAULT_TIER_CONFIG))

                        with gr.Accordion("Batas Saldo Rata-Rata 30 Hari & Masa Tenggang (Grace Period)", open=True):
                            with gr.Row():
                                cfg_prem_min_input = gr.Number(
                                    value=20_000_000, minimum=1, precision=0,
                                    label="Batas Saldo Minimal Premium (Rp)",
                                )
                                cfg_prio_min_input = gr.Number(
                                    value=75_000_000, minimum=2, precision=0,
                                    label="Batas Saldo Priority — Strict > Nilai Ini (Rp)",
                                )
                                cfg_grace_days_input = gr.Number(
                                    value=30, minimum=1, maximum=365, precision=0,
                                    label="Durasi Grace Period Downgrade (Hari)",
                                )

                        with gr.Accordion("Kuota Transfer Gratis & Cashback per Tier", open=True):
                            with gr.Row():
                                cfg_reg_quota_input = gr.Number(value=0, minimum=0, maximum=10_000, precision=0, label="Regular — Kuota Transfer Gratis/Bln")
                                cfg_reg_cb_input = gr.Number(value=0.0, minimum=0.0, maximum=50.0, step=0.25, label="Regular — Cashback (%)")
                            with gr.Row():
                                cfg_prem_quota_input = gr.Number(value=20, minimum=0, maximum=10_000, precision=0, label="Premium — Kuota Transfer Gratis/Bln")
                                cfg_prem_cb_input = gr.Number(value=1.0, minimum=0.0, maximum=50.0, step=0.25, label="Premium — Cashback (%)")
                            with gr.Row():
                                cfg_prio_quota_input = gr.Number(value=100, minimum=0, maximum=10_000, precision=0, label="Priority — Kuota Transfer Gratis/Bln")
                                cfg_prio_cb_input = gr.Number(value=2.0, minimum=0.0, maximum=50.0, step=0.25, label="Priority — Cashback (%)")

                        with gr.Accordion("Kurs Referensi Multi-Currency Wallet (IDR per 1 Unit)", open=True):
                            with gr.Row():
                                cfg_fx_usd_input = gr.Number(value=16_000, minimum=1, precision=0, label="USD (Rp)")
                                cfg_fx_sgd_input = gr.Number(value=11_900, minimum=1, precision=0, label="SGD (Rp)")
                                cfg_fx_eur_input = gr.Number(value=17_300, minimum=1, precision=0, label="EUR (Rp)")
                                cfg_fx_jpy_input = gr.Number(value=106, minimum=1, precision=0, label="JPY (Rp)")

                        cfg_reset_confirm_cb = gr.Checkbox(
                            value=False,
                            label="Saya yakin ingin mereset seluruh konfigurasi tier & kurs FX ke nilai default",
                            elem_classes=["ci-confirm-check"],
                        )
                        with gr.Row():
                            cfg_save_btn = gr.Button("Simpan Konfigurasi Tier", variant="primary")
                            cfg_reset_btn = gr.Button("Reset ke Default", variant="stop", interactive=False)
                        cfg_status_md = gr.HTML("")

                    # TAB ADMIN 6 (Pilihan 2B): BIAYA ADMIN BULANAN (di luar AUTH_OUTPUT_COUNT = 71)
                    with gr.TabItem("Biaya Admin Bulanan") as admin_monthly_fee_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Biaya Admin Bulanan & Manajemen Tunggakan", scale=3)
                                mfee_reload_btn = gr.Button("Muat Ulang", variant="secondary", scale=0)
                            mfee_summary_md = gr.Markdown(render_monthly_fee_summary_md(DEFAULT_TIER_CONFIG))

                        with gr.Accordion("Tarif Biaya Admin Bulanan per Tier (Rp)", open=True):
                            gr.Markdown(
                                "Referensi tarif ideal: **Regular: Rp 0–15.000** &bull; **Premium: Rp 0–5.000** &bull; **Priority: Rp 0**. "
                                "Perubahan bersifat *forward-only* dan tercatat di log audit."
                            )
                            with gr.Row():
                                mfee_reg_input = gr.Number(
                                    value=DEFAULT_MONTHLY_ADMIN_FEE_RP["regular"],
                                    minimum=0,
                                    maximum=MAX_MONTHLY_ADMIN_FEE_RP,
                                    precision=0,
                                    label="Tarif Regular (Rp / bulan)",
                                )
                                mfee_prem_input = gr.Number(
                                    value=DEFAULT_MONTHLY_ADMIN_FEE_RP["premium"],
                                    minimum=0,
                                    maximum=MAX_MONTHLY_ADMIN_FEE_RP,
                                    precision=0,
                                    label="Tarif Premium (Rp / bulan)",
                                )
                                mfee_prio_input = gr.Number(
                                    value=DEFAULT_MONTHLY_ADMIN_FEE_RP["priority"],
                                    minimum=0,
                                    maximum=MAX_MONTHLY_ADMIN_FEE_RP,
                                    precision=0,
                                    label="Tarif Priority (Rp / bulan)",
                                )
                            mfee_impact_html = gr.HTML(
                                render_monthly_fee_impact_html(
                                    DEFAULT_MONTHLY_ADMIN_FEE_RP["regular"],
                                    DEFAULT_MONTHLY_ADMIN_FEE_RP["premium"],
                                    DEFAULT_MONTHLY_ADMIN_FEE_RP["priority"],
                                )
                            )

                        with gr.Accordion("Batas Tunggakan (0–1.200 Bulan) & Simulasi Dampak Live", open=True):
                            mfee_max_arrears_input = gr.Number(
                                value=DEFAULT_MAX_ARREARS_MONTHS,
                                minimum=MIN_ARREARS_MONTHS,
                                maximum=MAX_ARREARS_MONTHS,
                                precision=0,
                                label="Batas Maksimal Tunggakan (bulan, rentang keras 0–1.200 / 100 tahun)",
                            )
                            mfee_friction_html = gr.HTML(render_arrears_friction_html(DEFAULT_MAX_ARREARS_MONTHS))
                            mfee_sim_table_html = gr.HTML(
                                render_arrears_simulation_table_html(
                                    DEFAULT_MONTHLY_ADMIN_FEE_RP["regular"],
                                    DEFAULT_MAX_ARREARS_MONTHS,
                                )
                            )
                            mfee_confirm_cb = gr.Checkbox(
                                value=False,
                                visible=False,
                                label="Saya memahami risiko batas tunggakan tinggi (4–60 bulan) terhadap nasabah pasif",
                                elem_classes=["ci-confirm-check"],
                            )
                            mfee_confirm_phrase_input = gr.Textbox(
                                value="",
                                visible=False,
                                label=f"Ketik frasa konfirmasi eksak untuk batas > 60 bulan: {ARREARS_CONFIRM_PHRASE}",
                                placeholder=ARREARS_CONFIRM_PHRASE,
                            )
                            mfee_save_btn = gr.Button("Simpan Tarif & Batas Tunggakan", variant="primary")
                            mfee_cfg_status_md = gr.HTML("")

                        with gr.Accordion("Pratinjau & Eksekusi Periode (YYYY-MM)", open=True):
                            gr.Markdown(
                                "Eksekusi bersifat **eksplisit manual oleh Admin Bank** (tanpa cron/polling latar dan tanpa efek samping saat nasabah login). "
                                "Idempoten per nasabah dan periode `YYYY-MM`."
                            )
                            with gr.Row():
                                mfee_period_input = gr.Textbox(
                                    value=datetime.now().strftime("%Y-%m"),
                                    label="Periode Penagihan (YYYY-MM)",
                                    placeholder="2026-12",
                                    scale=1,
                                )
                                mfee_preview_btn = gr.Button("Pratinjau Biaya Admin", variant="secondary", scale=0)
                                mfee_execute_btn = gr.Button("Jalankan Biaya Admin Periode", variant="stop", scale=0)
                            mfee_run_status_md = gr.HTML("")
                            mfee_preview_summary_html = gr.HTML("")
                            mfee_preview_table = gr.Dataframe(
                                headers=MONTHLY_FEE_PREVIEW_HEADERS,
                                datatype=["str"] * len(MONTHLY_FEE_PREVIEW_HEADERS),
                                interactive=False,
                                label="Hasil Pratinjau / Eksekusi Biaya Admin Bulanan",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

                    # TAB ADMIN 7 (Pilihan 2C-3): DEPOSITO BERJANGKA (di luar AUTH_OUTPUT_COUNT = 71)
                    with gr.TabItem("Deposito Berjangka") as admin_td_tab:
                        with gr.Column(elem_classes=["ci-card"]):
                            with gr.Row():
                                gr.Markdown("### Deposito Berjangka — Konfigurasi & Eksposur Global", scale=3)
                                admin_td_reload_btn = gr.Button("Muat Ulang Ringkasan", variant="secondary", scale=0)
                            admin_td_overview_html = gr.HTML(
                                render_admin_term_deposit_overview_html(None, DEFAULT_TERM_DEPOSIT_CONFIG)
                            )

                        with gr.Accordion("Pengaturan Produk Deposito Berjangka (Forward-Only)", open=True):
                            gr.Markdown(
                                "Perubahan bunga, penalti, dan batas hanya berlaku untuk **kontrak baru**. "
                                "Kontrak lama tetap memegang suku bunga & penalti yang terkunci saat pembukaan."
                            )
                            admin_td_enabled_cb = gr.Checkbox(
                                value=bool(DEFAULT_TERM_DEPOSIT_CONFIG["enabled"]),
                                label="Aktifkan layanan Deposito Berjangka untuk nasabah baru",
                            )
                            with gr.Row():
                                admin_td_rate_30_input = gr.Number(
                                    value=DEFAULT_TERM_DEPOSIT_TENORS[30],
                                    minimum=0,
                                    maximum=100,
                                    step=0.1,
                                    label="Bunga Tenor 30 Hari (% p.a.)",
                                )
                                admin_td_rate_90_input = gr.Number(
                                    value=DEFAULT_TERM_DEPOSIT_TENORS[90],
                                    minimum=0,
                                    maximum=100,
                                    step=0.1,
                                    label="Bunga Tenor 90 Hari (% p.a.)",
                                )
                                admin_td_rate_180_input = gr.Number(
                                    value=DEFAULT_TERM_DEPOSIT_TENORS[180],
                                    minimum=0,
                                    maximum=100,
                                    step=0.1,
                                    label="Bunga Tenor 180 Hari (% p.a.)",
                                )
                            with gr.Row():
                                admin_td_min_principal_input = gr.Number(
                                    value=DEFAULT_MIN_PRINCIPAL_RP,
                                    minimum=1,
                                    precision=0,
                                    label="Pokok Minimum (Rp)",
                                )
                                admin_td_max_active_input = gr.Number(
                                    value=DEFAULT_MAX_ACTIVE_PER_ACCOUNT,
                                    minimum=1,
                                    maximum=100,
                                    precision=0,
                                    label="Maks Kontrak Aktif / Akun",
                                )
                                admin_td_penalty_pct_input = gr.Number(
                                    value=DEFAULT_EARLY_BREAK_PENALTY_PCT,
                                    minimum=0,
                                    maximum=100,
                                    step=0.1,
                                    label="Penalti Cair Dini (%)",
                                )
                                admin_td_buffer_ratio_input = gr.Number(
                                    value=DEFAULT_TREASURY_LIQUIDITY_BUFFER_RATIO,
                                    minimum=0.01,
                                    maximum=1.0,
                                    step=0.05,
                                    label="Rasio Buffer Likuiditas Treasury (0.01–1.0)",
                                )
                            admin_td_reason_input = gr.Textbox(
                                label="Alasan Perubahan (Opsional, tercatat di Log Audit)",
                                placeholder="Contoh: Penyesuaian suku bunga Q1",
                            )
                            admin_td_save_btn = gr.Button("Simpan Konfigurasi Deposito", variant="primary")
                            admin_td_status_html = gr.HTML("")

                        with gr.Accordion("Daftar Kontrak Deposito Global (Read-Only)", open=True):
                            admin_td_status_filter_dd = gr.Dropdown(
                                choices=_TD_STATUS_FILTER_CHOICES,
                                value="all",
                                allow_custom_value=False,
                                label="Filter Status Kontrak",
                            )
                            admin_td_contracts_table = gr.Dataframe(
                                headers=TERM_DEPOSIT_ADMIN_HEADERS,
                                datatype=["str"] * len(TERM_DEPOSIT_ADMIN_HEADERS),
                                interactive=False,
                                label="Seluruh Kontrak Deposito Nasabah",
                                wrap=True,
                                elem_classes=["ci-wide-table"],
                            )

    # ═══════════════════════════════════════════════════════════
    #  EVENT HANDLERS
    # ═══════════════════════════════════════════════════════════
    premium_tab_outputs = [
        analytics_locked_html,
        analytics_content_group,
        analytics_month_dd,
        analytics_report_html,
        analytics_table,
        goals_locked_html,
        goals_content_group,
        goals_summary_html,
        goals_cards_html,
        goals_select_dd,
        goals_edit_dd,
        stmt_locked_html,
        stmt_content_group,
        stmt_month_dd,
        stmt_summary_html,
        stmt_table,
        stmt_dl_html_btn,
        stmt_dl_csv_btn,
        stmt_status_md,
    ]
    priority_tab_outputs = [
        prio_locked_html,
        prio_content_group,
        wealth_summary_html,
        fx_wallets_html,
        fx_tx_table,
        inv_summary_html,
        inv_holdings_table,
        inv_tx_table,
        advisor_report_html,
        adv_start_input,
        adv_end_input,
        adv_summary_html,
        adv_table,
        adv_dl_html_btn,
        adv_dl_csv_btn,
        adv_status_md,
    ]
    auth_transition_outputs = [
        bank_session_state,
        bank_auth_view,
        bank_app_view,
        bank_header_md,
        bank_customer_view,
        bank_admin_view,
        bank_stats_html,
        bank_admin_stats_html,
        bank_card_html,
        bank_card_info_md,
        bank_recent_table,
        bank_otp_html,
        bank_mutations_table,
        bank_card_status,
        bank_deposit_status,
        bank_otp_status,
        bank_transfer_status,
        bank_transfer_policy_md,
        bank_vault_id_state,
        bank_account_switcher_dd,
        bank_logout_all_btn,
        bank_add_account_panel,
        bank_add_acc_open_state,
        bank_tab_user_box,
        bank_card_revealed_state,
        bank_toggle_card_btn,
        auth_accounts_table,
        auth_target_dd,
        auth_treasury_md,
        auth_treasury_table,
        auth_sub_tax_input,
        auth_trf_fee_input,
        auth_trf_tax_input,
        auth_allow_reg_cb,
        auth_status_md,
        bank_transfer_preview_html,
    ] + premium_tab_outputs + priority_tab_outputs

    _bank_extras_outputs = [
        goals_status_md,
        fx_status_md,
        inv_status_md,
        ovr_status_md,
        cfg_status_md,
        audit_totals_md,
        audit_table,
        ovr_target_dd,
        ovr_log_table,
        fx_currency_dd,
        admin_sim_status_md,
        admin_sim_target_dd,
        admin_market_monitor_html,
    ]
    _bank_empty_inputs = [
        bank_session_state,
        mut_search_input,
        auth_treasury_search,
        audit_search,
        stmt_month_dd,
    ]
    _bank_empty_outputs = [
        recent_empty_html,
        mutations_empty_html,
        stmt_empty_html,
        fx_empty_html,
        inv_empty_html,
        treasury_empty_html,
        accounts_empty_html,
        audit_empty_html,
        ovr_empty_html,
        goals_alloc_empty_html,
        goal_alloc_btn,
        goal_withdraw_btn,
    ]

    bank_demo.load(
        fn=handle_bank_boot,
        inputs=[bank_vault_id_state, bank_tab_user_box],
        outputs=auth_transition_outputs + [bank_setup_group, bank_login_reg_group, bank_reg_note_md, bank_login_status, bank_login_password],
        js=LOAD_TAB_USER_BANK_JS,
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_setup_btn.click(
        fn=handle_bank_setup,
        inputs=[bank_vault_id_state, bank_setup_username, bank_setup_display, bank_setup_password, bank_setup_confirm],
        outputs=auth_transition_outputs + [bank_setup_status, bank_setup_password, bank_setup_confirm],
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_login_btn.click(
        fn=handle_bank_login,
        inputs=[bank_vault_id_state, bank_login_username, bank_login_password],
        outputs=auth_transition_outputs + [bank_login_status, bank_login_password],
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_login_password.submit(
        fn=handle_bank_login,
        inputs=[bank_vault_id_state, bank_login_username, bank_login_password],
        outputs=auth_transition_outputs + [bank_login_status, bank_login_password],
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_reg_btn.click(
        fn=handle_bank_register,
        inputs=[bank_vault_id_state, bank_reg_username, bank_reg_display, bank_reg_password, bank_reg_confirm],
        outputs=auth_transition_outputs + [bank_reg_status, bank_reg_password, bank_reg_confirm],
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_toggle_add_acc_btn.click(
        fn=handle_bank_toggle_add_acc,
        inputs=[bank_vault_id_state, bank_session_state, bank_add_acc_open_state],
        outputs=[
            bank_add_account_panel,
            bank_add_acc_open_state,
            bank_account_switcher_dd,
            bank_logout_all_btn,
            bank_add_status,
            bank_add_password,
            bank_add_reg_info_md,
            bank_add_reg_status,
            bank_add_reg_password,
            bank_add_reg_confirm,
        ],
    )
    bank_add_cancel_btn.click(
        fn=lambda: (gr.update(visible=False), False, "", "", "", "", ""),
        outputs=[
            bank_add_account_panel,
            bank_add_acc_open_state,
            bank_add_status,
            bank_add_password,
            bank_add_reg_status,
            bank_add_reg_password,
            bank_add_reg_confirm,
        ],
    )
    bank_add_reg_cancel_btn.click(
        fn=lambda: (gr.update(visible=False), False, "", "", "", "", ""),
        outputs=[
            bank_add_account_panel,
            bank_add_acc_open_state,
            bank_add_status,
            bank_add_password,
            bank_add_reg_status,
            bank_add_reg_password,
            bank_add_reg_confirm,
        ],
    )
    bank_add_reg_submit_btn.click(
        fn=handle_bank_register_in_app,
        inputs=[
            bank_vault_id_state,
            bank_session_state,
            bank_add_reg_username,
            bank_add_reg_display,
            bank_add_reg_password,
            bank_add_reg_confirm,
            bank_add_reg_switch_cb,
        ],
        outputs=auth_transition_outputs + [
            bank_add_reg_status,
            bank_add_reg_username,
            bank_add_reg_display,
            bank_add_reg_password,
            bank_add_reg_confirm,
        ],
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_add_reg_confirm.submit(
        fn=handle_bank_register_in_app,
        inputs=[
            bank_vault_id_state,
            bank_session_state,
            bank_add_reg_username,
            bank_add_reg_display,
            bank_add_reg_password,
            bank_add_reg_confirm,
            bank_add_reg_switch_cb,
        ],
        outputs=auth_transition_outputs + [
            bank_add_reg_status,
            bank_add_reg_username,
            bank_add_reg_display,
            bank_add_reg_password,
            bank_add_reg_confirm,
        ],
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)
    bank_add_submit_btn.click(
        fn=handle_bank_add_account,
        inputs=[bank_vault_id_state, bank_add_username, bank_add_password],
        outputs=auth_transition_outputs + [bank_add_status, bank_add_username, bank_add_password],
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_add_password.submit(
        fn=handle_bank_add_account,
        inputs=[bank_vault_id_state, bank_add_username, bank_add_password],
        outputs=auth_transition_outputs + [bank_add_status, bank_add_username, bank_add_password],
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_account_switcher_dd.input(
        fn=handle_bank_switch_account,
        inputs=[bank_vault_id_state, bank_session_state, bank_account_switcher_dd],
        outputs=auth_transition_outputs,
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_logout_btn.click(
        fn=handle_bank_logout,
        inputs=[bank_vault_id_state, bank_session_state],
        outputs=auth_transition_outputs + [bank_login_status, bank_login_password],
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_logout_all_btn.click(
        fn=handle_bank_logout_all,
        inputs=[bank_vault_id_state, bank_session_state],
        outputs=auth_transition_outputs + [bank_login_status, bank_login_password],
    ).then(
        fn=_sync_bank_extras,
        inputs=[bank_session_state],
        outputs=_bank_extras_outputs,
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    ).then(fn=None, inputs=[bank_tab_user_box], js=SAVE_TAB_USER_BANK_JS)

    bank_refresh_all_btn.click(
        fn=handle_refresh_all,
        inputs=[bank_vault_id_state, bank_session_state, transfer_amount_input],
        outputs=[
            bank_customer_view,
            bank_admin_view,
            bank_stats_html,
            bank_admin_stats_html,
            bank_card_html,
            bank_card_info_md,
            bank_recent_table,
            bank_otp_html,
            bank_mutations_table,
            bank_transfer_policy_md,
            bank_transfer_preview_html,
            bank_account_switcher_dd,
            bank_logout_all_btn,
            bank_card_revealed_state,
            bank_toggle_card_btn,
            auth_accounts_table,
            auth_target_dd,
            auth_treasury_md,
            auth_treasury_table,
            auth_sub_tax_input,
            auth_trf_fee_input,
            auth_trf_tax_input,
            auth_allow_reg_cb,
        ] + premium_tab_outputs + priority_tab_outputs,
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )

    bank_toggle_card_btn.click(
        fn=handle_toggle_card_details,
        inputs=[bank_session_state, bank_card_revealed_state],
        outputs=[bank_card_revealed_state, bank_card_html, bank_toggle_card_btn, bank_card_status],
    )
    generate_demo_card_btn.click(
        fn=handle_generate_demo_card,
        inputs=[bank_session_state, demo_holder_input],
        outputs=[bank_card_status, bank_stats_html, bank_card_html, bank_card_info_md, bank_card_revealed_state, bank_toggle_card_btn],
    )
    link_card_btn.click(
        fn=handle_link_dummy_card,
        inputs=[bank_session_state, manual_holder_input, bank_card_number_input, bank_card_expiry_input, bank_card_cvv_input],
        outputs=[
            bank_card_status,
            bank_stats_html,
            bank_card_html,
            bank_card_info_md,
            bank_card_number_input,
            bank_card_expiry_input,
            bank_card_cvv_input,
            bank_card_revealed_state,
            bank_toggle_card_btn,
        ],
    )

    def _wire_bank_locked(btn, fn, inputs, outputs, idle_label, busy_label="Memproses...", confirm_cb=None, idem_state=None, idem_prefix="tx"):
        if idem_state is not None:
            def _lock_idem():
                return gr.update(interactive=False, value=busy_label), f"{idem_prefix}-{uuid.uuid4().hex}"
            def _unlock_idem():
                if confirm_cb is not None:
                    return False, gr.update(interactive=False, value=idle_label), ""
                return gr.update(interactive=True, value=idle_label), ""
            btn.click(
                fn=_lock_idem,
                outputs=[btn, idem_state],
                show_progress="hidden",
            ).then(
                fn=fn,
                inputs=inputs,
                outputs=outputs,
                trigger_mode="once",
                show_progress="minimal",
            ).then(
                fn=_unlock_idem,
                outputs=([confirm_cb, btn, idem_state] if confirm_cb is not None else [btn, idem_state]),
                show_progress="hidden",
            ).then(
                fn=_sync_bank_empty_banners,
                inputs=_bank_empty_inputs,
                outputs=_bank_empty_outputs,
                show_progress="hidden",
            )
            return

        def _unlock():
            if confirm_cb is not None:
                return False, gr.update(interactive=False, value=idle_label)
            return gr.update(interactive=True, value=idle_label)

        btn.click(
            fn=lambda: gr.update(interactive=False, value=busy_label),
            outputs=[btn],
            show_progress="hidden",
        ).then(
            fn=fn,
            inputs=inputs,
            outputs=outputs,
            trigger_mode="once",
            show_progress="minimal",
        ).then(
            fn=_unlock,
            outputs=([confirm_cb, btn] if confirm_cb is not None else [btn]),
            show_progress="hidden",
        ).then(
            fn=_sync_bank_empty_banners,
            inputs=_bank_empty_inputs,
            outputs=_bank_empty_outputs,
            show_progress="hidden",
        )

    transfer_confirm_cb.change(
        fn=handle_confirm_transfer,
        inputs=[transfer_confirm_cb],
        outputs=[transfer_submit_btn, transfer_idem_key],
        show_progress="hidden",
    )
    gr.on(
        triggers=[transfer_recipient_input.change, transfer_note_input.change],
        fn=lambda: (False, gr.update(interactive=False), ""),
        outputs=[transfer_confirm_cb, transfer_submit_btn, transfer_idem_key],
        show_progress="hidden",
    )
    transfer_amount_input.change(
        fn=handle_transfer_amount_preview,
        inputs=[bank_session_state, transfer_amount_input],
        outputs=[bank_transfer_preview_html],
    ).then(
        fn=lambda: (False, gr.update(interactive=False), ""),
        outputs=[transfer_confirm_cb, transfer_submit_btn, transfer_idem_key],
        show_progress="hidden",
    )
    transfer_submit_btn.click(
        fn=handle_transfer_p2p,
        inputs=[bank_session_state, transfer_recipient_input, transfer_amount_input, transfer_note_input, transfer_idem_key],
        outputs=[
            bank_transfer_status,
            bank_stats_html,
            bank_card_html,
            bank_recent_table,
            bank_mutations_table,
            bank_transfer_policy_md,
            bank_transfer_preview_html,
            bank_card_revealed_state,
            bank_toggle_card_btn,
            transfer_recipient_input,
            transfer_note_input,
        ] + premium_tab_outputs + priority_tab_outputs,
        trigger_mode="once",
        show_progress="minimal",
    ).then(
        fn=lambda: (False, gr.update(interactive=False), ""),
        outputs=[transfer_confirm_cb, transfer_submit_btn, transfer_idem_key],
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )

    deposit_outputs = [
        bank_deposit_status,
        bank_stats_html,
        bank_card_html,
        bank_recent_table,
        bank_mutations_table,
        bank_transfer_policy_md,
        bank_transfer_preview_html,
        bank_card_revealed_state,
        bank_toggle_card_btn,
    ] + premium_tab_outputs + priority_tab_outputs
    deposit_preset_25k_btn.click(fn=lambda: 25_000, outputs=[deposit_amount_input])
    deposit_preset_50k_btn.click(fn=lambda: 50_000, outputs=[deposit_amount_input])
    deposit_preset_100k_btn.click(fn=lambda: 100_000, outputs=[deposit_amount_input])

    _wire_bank_locked(
        deposit_btn,
        handle_deposit,
        [bank_session_state, deposit_amount_input, deposit_note_input, transfer_amount_input],
        deposit_outputs,
        idle_label="Tambahkan Saldo ke Rekening",
    )

    otp_refresh_btn.click(
        fn=handle_refresh_otp,
        inputs=[bank_session_state],
        outputs=[bank_otp_status, bank_otp_html, bank_stats_html],
    )
    otp_test_btn.click(
        fn=handle_send_test_otp,
        inputs=[bank_session_state],
        outputs=[bank_otp_status, bank_otp_html, bank_stats_html],
    )

    mut_refresh_btn.click(
        fn=handle_refresh_mutations,
        inputs=[bank_session_state, mut_search_input],
        outputs=[bank_mutations_table],
    ).then(
        fn=lambda: gr.Info("Daftar mutasi diperbarui."),
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )
    mut_search_input.change(
        fn=handle_refresh_mutations,
        inputs=[bank_session_state, mut_search_input],
        outputs=[bank_mutations_table],
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )

    # Wiring Tab 6: Financial Analytics
    analytics_outputs = [
        analytics_locked_html,
        analytics_content_group,
        analytics_month_dd,
        analytics_report_html,
        analytics_table,
    ]
    analytics_refresh_btn.click(
        fn=handle_analytics_refresh,
        inputs=[bank_session_state, analytics_month_dd],
        outputs=analytics_outputs,
    )
    analytics_month_dd.input(
        fn=handle_analytics_refresh,
        inputs=[bank_session_state, analytics_month_dd],
        outputs=analytics_outputs,
    )

    # Wiring Tab 7: Savings Goals
    goals_outputs = [goals_summary_html, goals_cards_html, goals_select_dd, goals_edit_dd, goals_status_md]
    _wire_bank_locked(
        goal_create_btn,
        handle_goal_create,
        [bank_session_state, goal_new_name, goal_new_target, goal_new_deadline, goal_new_note],
        goals_outputs + [goal_new_name, goal_new_deadline, goal_new_note],
        idle_label="+ Buat Target Tabungan",
    )
    goals_edit_dd.change(
        fn=handle_goal_select_edit,
        inputs=[bank_session_state, goals_edit_dd],
        outputs=[goal_edit_name, goal_edit_target, goal_edit_deadline, goal_edit_note],
    )
    _wire_bank_locked(
        goal_update_btn,
        handle_goal_update,
        [bank_session_state, goals_edit_dd, goal_edit_name, goal_edit_target, goal_edit_deadline, goal_edit_note],
        goals_outputs,
        idle_label="Simpan Perubahan Target",
    )
    _wire_bank_locked(
        goal_alloc_btn,
        handle_goal_allocate,
        [bank_session_state, goals_select_dd, goal_alloc_amount],
        goals_outputs,
        idle_label="+ Alokasikan ke Target",
    )
    _wire_bank_locked(
        goal_withdraw_btn,
        handle_goal_withdraw,
        [bank_session_state, goals_select_dd, goal_alloc_amount],
        goals_outputs,
        idle_label="- Tarik ke Saldo Bebas",
    )
    goal_delete_confirm_cb.change(
        fn=lambda ok: gr.update(interactive=bool(ok)),
        inputs=[goal_delete_confirm_cb],
        outputs=[goal_delete_btn],
        show_progress="hidden",
    )
    _wire_bank_locked(
        goal_delete_btn,
        handle_goal_delete,
        [bank_session_state, goals_edit_dd],
        goals_outputs,
        idle_label="Hapus Target",
        confirm_cb=goal_delete_confirm_cb,
    )

    # Wiring Tab 8: Monthly Statement
    stmt_outputs = [
        stmt_locked_html,
        stmt_content_group,
        stmt_month_dd,
        stmt_summary_html,
        stmt_table,
        stmt_dl_html_btn,
        stmt_dl_csv_btn,
        stmt_status_md,
    ]
    stmt_refresh_btn.click(
        fn=handle_statement_refresh,
        inputs=[bank_session_state, stmt_month_dd],
        outputs=stmt_outputs,
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )
    stmt_month_dd.input(
        fn=handle_statement_refresh,
        inputs=[bank_session_state, stmt_month_dd],
        outputs=stmt_outputs,
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )

    # Wiring Tab 9: Priority Lounge
    wealth_refresh_btn.click(fn=handle_wealth_refresh, inputs=[bank_session_state], outputs=[wealth_summary_html])
    advisor_refresh_btn.click(fn=handle_advisor_refresh, inputs=[bank_session_state], outputs=[advisor_report_html])

    prio_sync_common = [
        bank_stats_html,
        bank_card_html,
        bank_recent_table,
        bank_mutations_table,
        wealth_summary_html,
        fx_wallets_html,
        fx_tx_table,
        inv_summary_html,
        inv_holdings_table,
        inv_tx_table,
        advisor_report_html,
    ]
    _wire_bank_locked(
        fx_convert_btn,
        handle_fx_convert,
        [bank_session_state, fx_currency_dd, fx_direction_radio, fx_amount_input, fx_idem_state],
        [fx_status_md] + prio_sync_common,
        idle_label="Tukar Saldo Sekarang",
        idem_state=fx_idem_state,
        idem_prefix="fx",
    )
    _wire_bank_locked(
        inv_buy_btn,
        handle_inv_buy,
        [bank_session_state, inv_code_dd, inv_buy_amt_input, inv_idem_state],
        [inv_status_md] + prio_sync_common,
        idle_label="Beli Unit",
        idem_state=inv_idem_state,
        idem_prefix="invb",
    )
    _wire_bank_locked(
        inv_sell_btn,
        lambda tok, c, u, ik: handle_inv_sell(tok, c, u, sell_all=False, idem_key=ik),
        [bank_session_state, inv_code_dd, inv_sell_units_input, inv_idem_state],
        [inv_status_md] + prio_sync_common,
        idle_label="Jual Unit",
        idem_state=inv_idem_state,
        idem_prefix="invs",
    )
    inv_sell_all_confirm_cb.change(
        fn=lambda ok: gr.update(interactive=bool(ok)),
        inputs=[inv_sell_all_confirm_cb],
        outputs=[inv_sell_all_btn],
        show_progress="hidden",
    )
    _wire_bank_locked(
        inv_sell_all_btn,
        lambda tok, c, ik: handle_inv_sell(tok, c, 0, sell_all=True, idem_key=ik),
        [bank_session_state, inv_code_dd, inv_idem_state],
        [inv_status_md] + prio_sync_common,
        idle_label="Jual Semua Unit",
        confirm_cb=inv_sell_all_confirm_cb,
        idem_state=inv_idem_state,
        idem_prefix="invall",
    )
    adv_refresh_btn.click(
        fn=handle_adv_report_refresh,
        inputs=[bank_session_state, adv_start_input, adv_end_input],
        outputs=[adv_summary_html, adv_table, adv_dl_html_btn, adv_dl_csv_btn, adv_status_md],
    )

    auth_treasury_refresh_btn.click(
        fn=handle_treasury_filter,
        inputs=[bank_session_state, auth_treasury_search],
        outputs=[bank_admin_stats_html, auth_treasury_md, auth_treasury_table],
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )
    auth_treasury_search.change(
        fn=handle_treasury_filter,
        inputs=[bank_session_state, auth_treasury_search],
        outputs=[bank_admin_stats_html, auth_treasury_md, auth_treasury_table],
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )

    auth_refresh_btn.click(
        fn=handle_authority_refresh,
        inputs=[bank_session_state, auth_treasury_search],
        outputs=[
            bank_admin_stats_html,
            auth_accounts_table,
            auth_target_dd,
            auth_treasury_md,
            auth_treasury_table,
            auth_sub_tax_input,
            auth_trf_fee_input,
            auth_trf_tax_input,
            auth_allow_reg_cb,
            auth_status_md,
        ],
    ).then(
        fn=handle_admin_market_sim_load,
        inputs=[bank_session_state, admin_sim_target_dd],
        outputs=[admin_sim_target_dd, admin_market_monitor_html],
        show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners,
        inputs=_bank_empty_inputs,
        outputs=_bank_empty_outputs,
        show_progress="hidden",
    )
    admin_authority_tab.select(
        fn=handle_admin_market_sim_load,
        inputs=[bank_session_state, admin_sim_target_dd],
        outputs=[admin_sim_target_dd, admin_market_monitor_html],
    )
    admin_sim_target_dd.change(
        fn=handle_admin_market_target_change,
        inputs=[bank_session_state, admin_sim_target_dd],
        outputs=[admin_market_monitor_html],
        show_progress="hidden",
    )
    _admin_sim_outputs = [
        admin_sim_status_md,
        bank_admin_stats_html,
        auth_accounts_table,
        admin_sim_target_dd,
        admin_market_monitor_html,
    ]
    _wire_bank_locked(
        admin_sim_plus1_btn,
        lambda tok, target: handle_admin_market_simulate_day(tok, target, step_days=1, reset=False),
        [bank_session_state, admin_sim_target_dd],
        _admin_sim_outputs,
        idle_label="+1 Hari",
    )
    _wire_bank_locked(
        admin_sim_plus7_btn,
        lambda tok, target: handle_admin_market_simulate_day(tok, target, step_days=7, reset=False),
        [bank_session_state, admin_sim_target_dd],
        _admin_sim_outputs,
        idle_label="+7 Hari",
    )
    _wire_bank_locked(
        admin_sim_next_btn,
        lambda tok, target, days: handle_admin_market_simulate_day(tok, target, step_days=days, reset=False),
        [bank_session_state, admin_sim_target_dd, admin_sim_days_input],
        _admin_sim_outputs,
        idle_label="+N Hari (Kustom)",
    )
    _wire_bank_locked(
        admin_sim_reset_btn,
        lambda tok, target: handle_admin_market_simulate_day(tok, target, step_days=1, reset=True),
        [bank_session_state, admin_sim_target_dd],
        _admin_sim_outputs,
        idle_label="Reset Hari Ini",
    )
    _wire_bank_locked(
        auth_save_settings_btn,
        handle_authority_save_settings,
        [bank_session_state, auth_sub_tax_input, auth_trf_fee_input, auth_trf_tax_input, auth_allow_reg_cb],
        [
            auth_status_md,
            auth_sub_tax_input,
            auth_trf_fee_input,
            auth_trf_tax_input,
            auth_allow_reg_cb,
            bank_transfer_policy_md,
            bank_reg_note_md,
        ],
        idle_label="Simpan Kebijakan Bank",
    )
    auth_block_confirm_cb.change(
        fn=lambda ok: gr.update(interactive=bool(ok)),
        inputs=[auth_block_confirm_cb],
        outputs=[auth_block_btn],
        show_progress="hidden",
    )
    _wire_bank_locked(
        auth_block_btn,
        handle_authority_block,
        [bank_session_state, auth_target_dd, auth_block_reason_input, auth_treasury_search],
        [bank_admin_stats_html, auth_accounts_table, auth_target_dd, auth_treasury_md, auth_treasury_table, auth_status_md],
        idle_label="Blokir Rekening",
        confirm_cb=auth_block_confirm_cb,
    )
    _wire_bank_locked(
        auth_unblock_btn,
        handle_authority_unblock,
        [bank_session_state, auth_target_dd, auth_treasury_search],
        [bank_admin_stats_html, auth_accounts_table, auth_target_dd, auth_treasury_md, auth_treasury_table, auth_status_md],
        idle_label="Buka Blokir Rekening",
    )

    # Wiring Tahap 5A: Audit Transaksi & Override Tier (komponen mandiri, tidak mengubah AUTH_OUTPUT_COUNT)
    admin_audit_tab.select(
        fn=handle_audit_refresh, inputs=[bank_session_state, audit_search], outputs=[audit_totals_md, audit_table],
    ).then(
        fn=_sync_bank_empty_banners, inputs=_bank_empty_inputs, outputs=_bank_empty_outputs, show_progress="hidden",
    )
    audit_refresh_btn.click(
        fn=handle_audit_refresh, inputs=[bank_session_state, audit_search], outputs=[audit_totals_md, audit_table],
    ).then(
        fn=lambda: gr.Info("Log audit transaksi diperbarui."), show_progress="hidden",
    ).then(
        fn=_sync_bank_empty_banners, inputs=_bank_empty_inputs, outputs=_bank_empty_outputs, show_progress="hidden",
    )
    audit_search.change(
        fn=handle_audit_refresh, inputs=[bank_session_state, audit_search], outputs=[audit_totals_md, audit_table],
    ).then(
        fn=_sync_bank_empty_banners, inputs=_bank_empty_inputs, outputs=_bank_empty_outputs, show_progress="hidden",
    )
    admin_override_tab.select(
        fn=handle_override_tab_load, inputs=[bank_session_state, ovr_target_dd], outputs=[ovr_target_dd, ovr_log_table],
    ).then(
        fn=_sync_bank_empty_banners, inputs=_bank_empty_inputs, outputs=_bank_empty_outputs, show_progress="hidden",
    )
    _ovr_outputs = [ovr_status_md, bank_admin_stats_html, auth_accounts_table, ovr_target_dd, ovr_log_table, ovr_reason_input]
    _wire_bank_locked(
        ovr_apply_btn,
        handle_tier_override,
        [bank_session_state, ovr_target_dd, ovr_tier_radio, ovr_mode_radio, ovr_days_input, ovr_reason_input],
        _ovr_outputs,
        idle_label="Terapkan Override Tier",
    )
    _wire_bank_locked(
        ovr_release_btn,
        handle_tier_override_release,
        [bank_session_state, ovr_target_dd, ovr_reason_input],
        _ovr_outputs,
        idle_label="Lepas Override Aktif",
    )

    # Wiring Tahap 5B: Pengaturan Parameter Tier Dinamis (tidak mengubah AUTH_OUTPUT_COUNT)
    _cfg_base_outputs = [
        cfg_status_md,
        cfg_summary_md,
        cfg_prem_min_input,
        cfg_prio_min_input,
        cfg_grace_days_input,
        cfg_reg_quota_input,
        cfg_reg_cb_input,
        cfg_prem_quota_input,
        cfg_prem_cb_input,
        cfg_prio_quota_input,
        cfg_prio_cb_input,
        cfg_fx_usd_input,
        cfg_fx_sgd_input,
        cfg_fx_eur_input,
        cfg_fx_jpy_input,
        fx_currency_dd,
    ]
    _cfg_inputs = [
        bank_session_state,
        cfg_prem_min_input,
        cfg_prio_min_input,
        cfg_grace_days_input,
        cfg_reg_quota_input,
        cfg_reg_cb_input,
        cfg_prem_quota_input,
        cfg_prem_cb_input,
        cfg_prio_quota_input,
        cfg_prio_cb_input,
        cfg_fx_usd_input,
        cfg_fx_sgd_input,
        cfg_fx_eur_input,
        cfg_fx_jpy_input,
    ]
    admin_tier_cfg_tab.select(
        fn=handle_tier_config_load, inputs=[bank_session_state], outputs=_cfg_base_outputs,
    )
    cfg_reload_btn.click(
        fn=handle_tier_config_load, inputs=[bank_session_state], outputs=_cfg_base_outputs,
    )
    _wire_bank_locked(
        cfg_save_btn,
        handle_tier_config_save,
        _cfg_inputs,
        _cfg_base_outputs + [bank_admin_stats_html, auth_accounts_table],
        idle_label="Simpan Konfigurasi Tier",
    )
    cfg_reset_confirm_cb.change(
        fn=lambda ok: gr.update(interactive=bool(ok)),
        inputs=[cfg_reset_confirm_cb],
        outputs=[cfg_reset_btn],
        show_progress="hidden",
    )
    _wire_bank_locked(
        cfg_reset_btn,
        handle_tier_config_reset,
        [bank_session_state],
        _cfg_base_outputs + [bank_admin_stats_html, auth_accounts_table],
        idle_label="Reset ke Default",
        confirm_cb=cfg_reset_confirm_cb,
    )

    # Wiring Pilihan 2B: Biaya Admin Bulanan (komponen mandiri, tidak mengubah AUTH_OUTPUT_COUNT = 71)
    _mfee_load_outputs = [
        mfee_summary_md,
        mfee_reg_input,
        mfee_prem_input,
        mfee_prio_input,
        mfee_impact_html,
        mfee_max_arrears_input,
        mfee_friction_html,
        mfee_sim_table_html,
        mfee_confirm_cb,
        mfee_confirm_phrase_input,
        mfee_save_btn,
        mfee_period_input,
    ]
    _mfee_live_inputs = [
        bank_session_state,
        mfee_reg_input,
        mfee_prem_input,
        mfee_prio_input,
        mfee_max_arrears_input,
        mfee_confirm_cb,
        mfee_confirm_phrase_input,
    ]
    _mfee_live_outputs = [
        mfee_impact_html,
        mfee_friction_html,
        mfee_sim_table_html,
        mfee_confirm_cb,
        mfee_confirm_phrase_input,
        mfee_save_btn,
    ]
    admin_monthly_fee_tab.select(
        fn=handle_monthly_fee_tab_load, inputs=[bank_session_state], outputs=_mfee_load_outputs,
    )
    mfee_reload_btn.click(
        fn=handle_monthly_fee_tab_load, inputs=[bank_session_state], outputs=_mfee_load_outputs,
    )
    for _mfee_inp in (
        mfee_reg_input,
        mfee_prem_input,
        mfee_prio_input,
        mfee_max_arrears_input,
        mfee_confirm_cb,
        mfee_confirm_phrase_input,
    ):
        _mfee_inp.change(
            fn=handle_monthly_fee_live_change,
            inputs=_mfee_live_inputs,
            outputs=_mfee_live_outputs,
            show_progress="hidden",
        )
    mfee_save_btn.click(
        fn=handle_monthly_fee_config_save,
        inputs=_mfee_live_inputs,
        outputs=[
            mfee_cfg_status_md,
            mfee_summary_md,
            mfee_impact_html,
            mfee_friction_html,
            mfee_sim_table_html,
            mfee_confirm_cb,
            mfee_confirm_phrase_input,
            mfee_save_btn,
            cfg_summary_md,
            bank_admin_stats_html,
        ],
    )
    mfee_preview_btn.click(
        fn=handle_monthly_fee_preview,
        inputs=[bank_session_state, mfee_period_input],
        outputs=[mfee_run_status_md, mfee_preview_summary_html, mfee_preview_table],
    )
    _wire_bank_locked(
        mfee_execute_btn,
        handle_monthly_fee_execute,
        [bank_session_state, mfee_period_input, auth_treasury_search],
        [
            mfee_run_status_md,
            mfee_preview_summary_html,
            mfee_preview_table,
            mfee_summary_md,
            bank_admin_stats_html,
            auth_accounts_table,
            auth_treasury_md,
            auth_treasury_table,
        ],
        idle_label="Jalankan Biaya Admin Periode",
    )

    # Wiring Pilihan 2C-3: Deposito Berjangka Admin & Nasabah (di luar AUTH_OUTPUT_COUNT = 71)
    _admin_td_load_outputs = [
        admin_td_overview_html,
        admin_td_enabled_cb,
        admin_td_rate_30_input,
        admin_td_rate_90_input,
        admin_td_rate_180_input,
        admin_td_min_principal_input,
        admin_td_max_active_input,
        admin_td_penalty_pct_input,
        admin_td_buffer_ratio_input,
        admin_td_contracts_table,
    ]
    admin_td_tab.select(
        fn=handle_admin_td_load,
        inputs=[bank_session_state, admin_td_status_filter_dd],
        outputs=_admin_td_load_outputs,
    )
    admin_td_reload_btn.click(
        fn=handle_admin_td_load,
        inputs=[bank_session_state, admin_td_status_filter_dd],
        outputs=_admin_td_load_outputs,
    )
    admin_td_status_filter_dd.change(
        fn=handle_admin_td_filter,
        inputs=[bank_session_state, admin_td_status_filter_dd],
        outputs=[admin_td_overview_html, admin_td_contracts_table],
        show_progress="hidden",
    )
    admin_td_save_btn.click(
        fn=handle_admin_td_save,
        inputs=[
            bank_session_state,
            admin_td_enabled_cb,
            admin_td_rate_30_input,
            admin_td_rate_90_input,
            admin_td_rate_180_input,
            admin_td_min_principal_input,
            admin_td_max_active_input,
            admin_td_penalty_pct_input,
            admin_td_buffer_ratio_input,
            admin_td_reason_input,
            admin_td_status_filter_dd,
        ],
        outputs=[
            admin_td_status_html,
            admin_td_overview_html,
            admin_td_contracts_table,
            ovr_log_table,
            bank_admin_stats_html,
            admin_td_reason_input,
        ],
    )

    _cust_td_panel_outputs = [
        cust_td_rules_html,
        cust_td_tenor_dd,
        cust_td_preview_html,
        cust_td_contracts_empty_html,
        cust_td_contracts_table,
        cust_td_select_dd,
        cust_td_early_warn_md,
        cust_td_early_confirm_cb,
    ]
    _cust_td_action_outputs = [
        cust_td_status_html,
        *_cust_td_panel_outputs,
        bank_stats_html,
        bank_recent_table,
        bank_mutations_table,
    ]
    customer_td_tab.select(
        fn=handle_customer_td_load,
        inputs=[bank_session_state, cust_td_principal_input, cust_td_tenor_dd],
        outputs=_cust_td_panel_outputs,
    )
    cust_td_reload_btn.click(
        fn=handle_customer_td_load,
        inputs=[bank_session_state, cust_td_principal_input, cust_td_tenor_dd],
        outputs=_cust_td_panel_outputs,
    )
    for _cust_td_inp in (cust_td_principal_input, cust_td_tenor_dd):
        _cust_td_inp.change(
            fn=handle_customer_td_preview,
            inputs=[bank_session_state, cust_td_principal_input, cust_td_tenor_dd],
            outputs=[cust_td_preview_html],
            show_progress="hidden",
        )
    cust_td_open_btn.click(
        fn=handle_customer_td_open,
        inputs=[bank_session_state, cust_td_principal_input, cust_td_tenor_dd],
        outputs=_cust_td_action_outputs,
    )
    cust_td_settle_btn.click(
        fn=handle_customer_td_settle,
        inputs=[bank_session_state, cust_td_select_dd, cust_td_principal_input, cust_td_tenor_dd],
        outputs=_cust_td_action_outputs,
    )
    cust_td_break_btn.click(
        fn=handle_customer_td_break_early,
        inputs=[
            bank_session_state,
            cust_td_select_dd,
            cust_td_early_confirm_cb,
            cust_td_principal_input,
            cust_td_tenor_dd,
        ],
        outputs=_cust_td_action_outputs,
    )

    # Wiring Tahap 2B: Simulasi & Kalkulator (mandiri, read-only, di luar AUTH_OUTPUT_COUNT = 71)
    calc_dep_mode_radio.change(
        fn=handle_calc_deposit_mode_change,
        inputs=[calc_dep_mode_radio],
        outputs=[calc_dep_period_input, calc_dep_routine_input],
        show_progress="hidden",
    )
    calc_dep_submit_btn.click(
        fn=handle_calc_periodic_deposit,
        inputs=[
            calc_dep_initial_input,
            calc_dep_target_input,
            calc_dep_mode_radio,
            calc_dep_unit_radio,
            calc_dep_period_input,
            calc_dep_routine_input,
        ],
        outputs=[calc_dep_result_html],
    )
    calc_fx_direction_radio.change(
        fn=handle_calc_fx_direction_change,
        inputs=[calc_fx_direction_radio],
        outputs=[calc_fx_amount_input],
        show_progress="hidden",
    )
    calc_fx_submit_btn.click(
        fn=handle_calc_shop_fx_estimate,
        inputs=[calc_fx_direction_radio, calc_fx_amount_input],
        outputs=[calc_fx_result_html],
    )
    calc_fx_refresh_btn.click(
        fn=handle_calc_shop_fx_estimate,
        inputs=[calc_fx_direction_radio, calc_fx_amount_input],
        outputs=[calc_fx_result_html],
    )
